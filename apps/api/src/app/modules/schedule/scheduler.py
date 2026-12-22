"""
排期定时任务 - 自动标记过期排期为已完成、自动取消人数不足课程

租户隔离：
- 定时任务运行在 APScheduler 线程，ContextVar 为空，若不设置租户会触发全表扫描跨租户操作。
- 每个任务开头查询所有 ACTIVE 租户，循环内 set_tenant_id(tenant.id) 后执行业务，
  单租户异常被隔离不影响其他租户，全部处理完后清理上下文。
"""

import hashlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.tenant_context import set_tenant_id
from app.modules.booking.service import BookingService
from app.modules.course.models import Course, CourseType
from app.modules.schedule.models import CourseSchedule, ScheduleStatus
from app.modules.schedule.service import ScheduleService
from app.modules.tenant.models import Tenant, TenantStatus

logger = logging.getLogger(__name__)

settings = get_settings()
schedule_service = ScheduleService()
booking_service = BookingService()


# ===========================================================================
# C-3：定时任务单实例保护（PostgreSQL advisory lock）
# ===========================================================================
# 多副本 / 多进程部署时，只允许一个实例启动并执行 APScheduler 任务，
# 否则同一扫描任务会被并发执行 N 次（重复取消、重复发消息、重复对账）。
#
# 为什么用 PostgreSQL advisory lock，而不是 Redis 分布式锁：
# 1) 不与业务缓存耦合：Redis 还承载 JWT 黑名单、RBAC 缓存、限流与会话，
#    一旦 Redis 重启 / 主从切换 / 误 flushdb，锁会莫名丢失，导致多实例同时跑任务；
# 2) 锁的生命周期绑定数据库连接：进程异常退出（kill -9、OOM）时连接断开，
#    PostgreSQL 自动释放会话级 advisory lock，不需要 TTL + 心跳续期逻辑；
# 3) 定时任务本来就要访问 PostgreSQL，不额外引入依赖。
SCHEDULER_ADVISORY_LOCK_KEY = 5_914_800_317  # 固定 key；改动此值等于换了一把新锁


class SchedulerAdvisoryLock:
    """基于 PostgreSQL 会话级 advisory lock 的单实例闸门。

    - 抢锁：``SELECT pg_try_advisory_lock(:key)``，非阻塞，抢不到立即返回 False。
    - 持锁：独占一条独立连接（NullPool，不占用应用连接池），保持到进程退出。
    - 释放：``pg_advisory_unlock`` + 关闭连接；进程异常退出时由 PG 断连自动释放。
    """

    def __init__(
        self,
        key: int = SCHEDULER_ADVISORY_LOCK_KEY,
        database_url: str | None = None,
    ) -> None:
        self._key = key
        self._database_url = database_url
        self._engine: AsyncEngine | None = None
        self._conn: AsyncConnection | None = None

    @property
    def held(self) -> bool:
        """当前对象是否仍持有锁。"""
        return self._conn is not None

    async def acquire(self) -> bool:
        """尝试抢锁；抢到返回 True 并保持连接，抢不到返回 False。"""
        url = self._database_url or settings.DATABASE_URL
        engine = create_async_engine(url, poolclass=NullPool, echo=False)
        try:
            conn = await engine.connect()
            result = await conn.execute(
                text("SELECT pg_try_advisory_lock(:key)"), {"key": self._key}
            )
            acquired = bool(result.scalar())
        except Exception as e:
            # 数据库不可用时 fail-closed：不启动调度器，避免多实例重复执行
            logger.exception(f"[定时任务] 获取单实例锁失败，本进程不启动调度器: {e}")
            await engine.dispose()
            return False

        if not acquired:
            await conn.close()
            await engine.dispose()
            return False

        self._engine = engine
        self._conn = conn
        return True

    async def release(self) -> None:
        """释放锁并关闭独占连接（幂等）。"""
        conn, engine = self._conn, self._engine
        self._conn = None
        self._engine = None
        if conn is None:
            return
        try:
            await conn.execute(
                text("SELECT pg_advisory_unlock(:key)"), {"key": self._key}
            )
        except Exception as e:
            # 连接可能已断开，PG 侧锁会随会话结束自动释放
            logger.warning(f"[定时任务] 释放单实例锁失败（PG 将随连接断开释放）: {e}")
        finally:
            try:
                await conn.close()
            finally:
                if engine is not None:
                    await engine.dispose()


# 进程级单例：main.py lifespan 启动时抢锁、关闭时释放
_scheduler_lock: SchedulerAdvisoryLock | None = None


async def acquire_scheduler_lock(database_url: str | None = None) -> bool:
    """抢定时任务单实例锁；已持有则直接返回 True。"""
    global _scheduler_lock
    if _scheduler_lock is not None and _scheduler_lock.held:
        return True
    lock = SchedulerAdvisoryLock(database_url=database_url)
    if not await lock.acquire():
        return False
    _scheduler_lock = lock
    logger.info(
        f"[定时任务] 已获得单实例锁 key={SCHEDULER_ADVISORY_LOCK_KEY}，本进程启动调度器"
    )
    return True


async def release_scheduler_lock() -> None:
    """释放定时任务单实例锁（幂等）。"""
    global _scheduler_lock
    lock, _scheduler_lock = _scheduler_lock, None
    if lock is None:
        return
    await lock.release()
    logger.info("[定时任务] 已释放单实例锁")


# ===========================================================================
# C-3（任务级）：单次任务执行的 advisory lock
# ===========================================================================
# 上面的 ``SchedulerAdvisoryLock`` 只保证「一个进程启动调度器」，粒度是进程：
# 一旦出现 reload、蓝绿发布重叠、或同进程内被手动触发（脚本 / 管理端点 /
# 多事件循环），同一任务仍可能并发执行（重复取消、重复退次、重复发消息）。
# 因此每个任务在执行期间再抢一把「按任务名」的独立锁：
# - key 由任务名稳定哈希得到，同名任务在所有副本上算出的 key 完全一致；
# - 拿不到锁 → 记 INFO 并跳过本次执行（不排队、不阻塞调度循环）；
# - 锁在 finally 中释放；进程/连接异常断开时 PostgreSQL 自动回收会话级锁。
SCHEDULER_TASK_LOCK_NAMESPACE = "dance-saas:apscheduler-task:"
# pg advisory lock 的 key 是 signed bigint，掩到 63bit 保证永远为正
SCHEDULER_TASK_LOCK_MASK = (1 << 63) - 1


def task_lock_key(task_name: str) -> int:
    """把任务名映射成稳定的 advisory lock key（sha256 前 8 字节 → 63bit 正整数）。"""
    digest = hashlib.sha256(
        f"{SCHEDULER_TASK_LOCK_NAMESPACE}{task_name}".encode()
    ).digest()
    return int.from_bytes(digest[:8], "big") & SCHEDULER_TASK_LOCK_MASK


@asynccontextmanager
async def task_advisory_lock(
    task_name: str,
    database_url: str | None = None,
) -> AsyncIterator[bool]:
    """任务级单实例闸门。

    Yields:
        True  = 抢到锁，调用方执行任务主体；
        False = 其他实例正在执行（或抢锁异常），调用方直接返回。

    实现要点：
    - 独占一条 NullPool 连接持锁，不占用应用连接池（任务执行期间连接池仍给业务用）；
    - 释放放在 finally，任务主体抛异常也会解锁；解锁失败只记 warning，
      PostgreSQL 会在连接关闭时自动回收会话级 advisory lock。
    """
    key = task_lock_key(task_name)
    engine = create_async_engine(
        database_url or settings.DATABASE_URL, poolclass=NullPool, echo=False
    )
    conn: AsyncConnection | None = None
    acquired = False
    try:
        try:
            conn = await engine.connect()
            result = await conn.execute(
                text("SELECT pg_try_advisory_lock(:key)"), {"key": key}
            )
            acquired = bool(result.scalar())
        except Exception as e:
            # 数据库不可用：任务主体本来也无法工作，fail-closed 跳过本次执行
            logger.warning(f"[定时任务] 任务 {task_name} 抢执行锁异常，本次跳过: {e}")
            acquired = False

        if not acquired:
            if conn is not None:
                logger.info(
                    f"[定时任务] 任务 {task_name} 正在其他实例执行，本次跳过 (key={key})"
                )
            yield False
            return

        yield True
    finally:
        if acquired and conn is not None:
            try:
                await conn.execute(
                    text("SELECT pg_advisory_unlock(:key)"), {"key": key}
                )
            except Exception as e:
                logger.warning(
                    f"[定时任务] 任务 {task_name} 释放执行锁失败"
                    f"（PG 将随连接断开释放）: {e}"
                )
        if conn is not None:
            try:
                await conn.close()
            except Exception as e:
                logger.warning(f"[定时任务] 任务 {task_name} 关闭持锁连接失败: {e}")
        try:
            await engine.dispose()
        except Exception as e:  # noqa: BLE001 - 清理失败不得覆盖任务本身的异常
            logger.warning(f"[定时任务] 任务 {task_name} 释放持锁引擎失败: {e}")


async def _get_active_tenants():
    """
    查询所有状态为 ACTIVE 的租户列表。

    注意：Tenant 模型不含 tenant_id 字段，tenant_query 自动注入不会过滤此查询，
    因此无需担心被当前 ContextVar 的租户过滤误伤。
    """
    async with SessionLocal() as db:
        result = await db.execute(
            select(Tenant).where(Tenant.status == TenantStatus.ACTIVE.value)
        )
        return result.scalars().all()


AUTO_FINISH_TASK_NAME = "auto_finish_expired_schedules"


async def auto_finish_expired_schedules():
    """自动将已结束的排期标记为 FINISHED（C-3：任务级单实例保护）。

    多副本 / 手动触发并发时，只有抢到 advisory lock 的实例真正执行，
    其余实例记 INFO 日志后直接跳过。
    """
    async with task_advisory_lock(AUTO_FINISH_TASK_NAME) as acquired:
        if not acquired:
            return
        await _auto_finish_expired_schedules_locked()


async def _auto_finish_expired_schedules_locked():
    """
    自动将已结束的排期标记为 FINISHED

    执行逻辑:
    1. 遍历所有 ACTIVE 租户，逐租户设置 ContextVar
    2. 找到 end_at + grace_period < now 且 status=NORMAL 的排期
    3. 将排期状态改为 FINISHED
    4. 关联预约状态流转:
       - CHECKED_IN(3) -> COMPLETED(4)   已签到的视为完成
       - BOOKED(1)     -> NO_SHOW(5)     约了没来的视为缺席

    单租户处理失败仅记录日志，不中断其他租户。
    """
    if not settings.AUTO_FINISH_ENABLED:
        return

    tenants = await _get_active_tenants()
    if not tenants:
        return

    for tenant in tenants:
        tenant_id = tenant.id
        set_tenant_id(tenant_id)
        try:
            async with SessionLocal() as db:
                now = datetime.now(UTC)
                grace = timedelta(minutes=settings.AUTO_FINISH_GRACE_MINUTES)

                result = await db.execute(
                    select(CourseSchedule).where(
                        CourseSchedule.end_at < now - grace,
                        CourseSchedule.status == ScheduleStatus.NORMAL.value,
                    )
                )
                schedules = result.scalars().all()

                if not schedules:
                    continue

                schedule_ids = [s.id for s in schedules]
                logger.info(
                    f"[定时任务][租户{tenant_id}] 发现 {len(schedule_ids)} 个已结束排期, "
                    f"grace={settings.AUTO_FINISH_GRACE_MINUTES}min, ids={schedule_ids}"
                )

                success_count = 0
                failed_count = 0

                # F6.3 T6.3.4：不再 bulk update 业务状态，逐排期调用 Service 收口，
                # 由 Service 统一处理 booking 终态 + 期卡首次激活 + 事务提交。
                # 基线选择“每排期一个 session”，避免单排期失败拖累其他排期。
                for schedule in schedules:
                    schedule_id = schedule.id
                    try:
                        async with SessionLocal() as item_db:
                            await booking_service.finalize_schedule_bookings(
                                item_db, schedule_id
                            )
                        success_count += 1
                        logger.info(
                            f"[定时任务][租户{tenant_id}] 排期 #{schedule_id} 收口完成"
                        )
                    except Exception as e:
                        failed_count += 1
                        logger.error(
                            f"[定时任务][租户{tenant_id}] 排期 #{schedule_id} 收口失败: {e}"
                        )

                logger.info(
                    f"[定时任务][租户{tenant_id}] 自动标记 {len(schedule_ids)} 个排期完成: "
                    f"成功 {success_count}, 失败 {failed_count}"
                )
        except Exception as e:
            logger.exception(
                f"[定时任务][租户{tenant_id}] 自动完成排期失败，已跳过该租户: {e}"
            )
            continue
        finally:
            set_tenant_id(None)


AUTO_CANCEL_TASK_NAME = "auto_cancel_underbooked_schedules"


async def auto_cancel_underbooked_schedules():
    """自动取消人数不足的常规课（C-3：任务级单实例保护）。

    多副本 / 手动触发并发时，只有抢到 advisory lock 的实例真正执行，
    其余实例记 INFO 日志后直接跳过（避免同一排期被重复取消、重复退次）。
    """
    async with task_advisory_lock(AUTO_CANCEL_TASK_NAME) as acquired:
        if not acquired:
            return
        await _auto_cancel_underbooked_schedules_locked()


async def _auto_cancel_underbooked_schedules_locked():
    """
    自动取消人数不足的常规课

    执行逻辑:
    1. 遍历所有 ACTIVE 租户，逐租户设置 ContextVar
    2. 常规课（course_types.code = "regular"）使用全局配置
       REGULAR_CLASS_MIN_STUDENTS / REGULAR_CLASS_CANCEL_BEFORE_MINUTES，
       课程类型若单独配置了值则以类型配置为准
    3. 找到 start_at - cancel_before_minutes < now 且 status=NORMAL 的排期
    4. 检查 booked_count < min_students
    5. 取消排期（自动处理学员预约和课时退还）
    6. 记录取消原因："预约人数不足（X/Y），系统自动取消"

    单租户处理失败仅记录日志，不中断其他租户。
    """
    if not getattr(settings, "AUTO_CANCEL_UNDERBOOKED_ENABLED", True):
        return

    tenants = await _get_active_tenants()
    if not tenants:
        return

    for tenant in tenants:
        tenant_id = tenant.id
        set_tenant_id(tenant_id)
        # 常规课阈值按租户配置（机构设置 → 预约配置），环境变量仅作兜底默认
        tenant_settings = tenant.settings or {}
        default_min = int(
            tenant_settings.get(
                "regular_min_students",
                getattr(settings, "REGULAR_CLASS_MIN_STUDENTS", 4),
            )
        )
        default_cancel = int(
            tenant_settings.get(
                "regular_cancel_minutes",
                getattr(settings, "REGULAR_CLASS_CANCEL_BEFORE_MINUTES", 90),
            )
        )
        try:
            async with SessionLocal() as db:
                now = datetime.now(UTC)

                # 生效阈值：课程类型显式配置优先，否则用全局常规课配置
                min_students_expr = func.coalesce(CourseType.min_students, default_min)
                cancel_minutes_expr = func.coalesce(
                    CourseType.cancel_before_minutes, default_cancel
                )

                # 查询需要检查的排期：
                # - 状态为 NORMAL
                # - 常规课，或课程类型显式启用（min_students/cancel 均非空）
                # - 当前时间已经到达或超过取消截止时间（start_at - cancel_before）
                # - C-4：排期尚未开始（start_at > now）
                #   取消截止条件对"已经开始的课"同样成立，若不加下界，历史排期（
                #   状态仍 NORMAL 但早已开课）会被回溯取消并触发退课退款。
                #   这里选择严格下界 start_at > now，而不是 start_at >= now - grace：
                #   宽限窗口仍会取消"已开课但开课不足 grace 分钟"的课，风险大于收益。
                # - 实际预约人数 < 最低人数
                query = (
                    select(
                        CourseSchedule.id,
                        CourseSchedule.booked_count,
                        CourseSchedule.start_at,
                        min_students_expr.label("min_students"),
                        cancel_minutes_expr.label("cancel_before_minutes"),
                        CourseType.name.label("type_name"),
                        Course.name.label("course_name"),
                    )
                    .join(Course, CourseSchedule.course_id == Course.id)
                    .join(CourseType, Course.course_type_code == CourseType.code)
                    .where(
                        CourseSchedule.status == ScheduleStatus.NORMAL.value,
                        or_(
                            CourseType.code == "regular",
                            and_(
                                CourseType.min_students.isnot(None),
                                CourseType.cancel_before_minutes.isnot(None),
                            ),
                        ),
                        # 注意：不能用 timedelta(minutes=列)，那会在 Python 侧抛 TypeError；
                        # 用 PostgreSQL make_interval(years,months,weeks,days,hours,mins) 做 SQL 时间运算。
                        CourseSchedule.start_at
                        - func.make_interval(0, 0, 0, 0, 0, cancel_minutes_expr)
                        <= now,
                        CourseSchedule.start_at > now,
                        CourseSchedule.booked_count < min_students_expr,
                    )
                )

                result = await db.execute(query)
                rows = result.all()

                if not rows:
                    continue

                logger.info(
                    f"[定时任务][租户{tenant_id}] 发现 {len(rows)} 个预约人数不足的排期，准备自动取消"
                )

                cancelled_count = 0
                failed_count = 0

                for row in rows:
                    schedule_id = row.id
                    booked = row.booked_count
                    min_req = row.min_students
                    cancel_minutes = row.cancel_before_minutes
                    type_name = row.type_name
                    course_name = row.course_name

                    try:
                        cancel_reason = f"预约人数不足（{booked}/{min_req}），系统自动取消"
                        # 复用现有的 cancel_schedule 逻辑处理学员预约和课时退还
                        async with SessionLocal() as item_db:
                            await schedule_service.cancel_schedule(
                                item_db,
                                schedule_id=schedule_id,
                                cancel_reason=cancel_reason,
                                operator_id=0,  # 0 表示系统自动取消
                            )
                        cancelled_count += 1
                        logger.info(
                            f"[定时任务][租户{tenant_id}] 自动取消排期 #{schedule_id}: "
                            f"{course_name}({type_name}), 已约{booked}人/最低{min_req}人, "
                            f"开课前{cancel_minutes}分钟不能取消"
                        )
                    except Exception as e:
                        failed_count += 1
                        logger.error(
                            f"[定时任务][租户{tenant_id}] 自动取消排期 #{schedule_id} 失败: {e}"
                        )

                logger.info(
                    f"[定时任务][租户{tenant_id}] 自动取消人数不足课程完成: "
                    f"成功 {cancelled_count}, 失败 {failed_count}"
                )
        except Exception as e:
            logger.exception(
                f"[定时任务][租户{tenant_id}] 自动取消人数不足排期失败，已跳过该租户: {e}"
            )
            continue
        finally:
            set_tenant_id(None)
