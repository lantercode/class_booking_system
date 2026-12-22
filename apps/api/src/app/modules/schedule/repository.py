"""
Schedule Repository - 排期数据访问层

提供排期相关的数据库操作，继承 TenantAwareRepository 实现自动多租户隔离。
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.base_repository import TenantAwareRepository
from app.modules.course.models import Course
from app.modules.schedule.models import CourseSchedule, ScheduleStatus


class ScheduleRepository(TenantAwareRepository[CourseSchedule]):
    """排期数据访问层"""

    model_class = CourseSchedule

    async def search(
        self,
        db: AsyncSession,
        *,
        course_id: int | None = None,
        course_name: str | None = None,
        category: str | None = None,
        course_type_code: str | None = None,
        teacher_id: int | None = None,
        classroom_id: int | None = None,
        status: int | None = None,
        display_status: int | None = None,
        start_from: datetime | None = None,
        start_to: datetime | None = None,
        page: int = 1,
        page_size: int = 20,
        grace_minutes: int = 30,
    ) -> tuple[list[CourseSchedule], int]:
        """搜索排期（支持多条件筛选）"""
        base_query = select(CourseSchedule)
        count_query = select(func.count()).select_from(CourseSchedule)

        needs_join = course_name or category or course_type_code
        if needs_join:
            base_query = base_query.join(Course, CourseSchedule.course_id == Course.id)
            count_query = count_query.join(Course, CourseSchedule.course_id == Course.id)

        if course_name:
            base_query = base_query.where(Course.name.ilike(f"%{course_name}%"))
            count_query = count_query.where(Course.name.ilike(f"%{course_name}%"))

        if category:
            base_query = base_query.where(Course.category == category)
            count_query = count_query.where(Course.category == category)

        if course_type_code:
            base_query = base_query.where(Course.course_type_code == course_type_code)
            count_query = count_query.where(Course.course_type_code == course_type_code)

        if course_id:
            base_query = base_query.where(CourseSchedule.course_id == course_id)
            count_query = count_query.where(CourseSchedule.course_id == course_id)

        if teacher_id:
            base_query = base_query.where(CourseSchedule.teacher_id == teacher_id)
            count_query = count_query.where(CourseSchedule.teacher_id == teacher_id)

        if classroom_id:
            base_query = base_query.where(CourseSchedule.classroom_id == classroom_id)
            count_query = count_query.where(CourseSchedule.classroom_id == classroom_id)

        if status is not None:
            base_query = base_query.where(CourseSchedule.status == status)
            count_query = count_query.where(CourseSchedule.status == status)

        if start_from:
            base_query = base_query.where(CourseSchedule.start_at >= start_from)
            count_query = count_query.where(CourseSchedule.start_at >= start_from)

        if start_to:
            base_query = base_query.where(CourseSchedule.start_at <= start_to)
            count_query = count_query.where(CourseSchedule.start_at <= start_to)

        # display_status 是「时间派生状态」，必须在 SQL 侧过滤：
        # 否则先分页再过滤会导致命中项不在当前页、total 与实际不符
        # （表现为「选了已取消却查不到，必须叠加日期范围」）。
        if display_status is not None:
            now = datetime.now(UTC)
            grace = timedelta(minutes=grace_minutes)
            cancelled = CourseSchedule.status == ScheduleStatus.CANCELLED.value
            finished = CourseSchedule.status == ScheduleStatus.FINISHED.value
            active = CourseSchedule.status.notin_(
                [ScheduleStatus.CANCELLED.value, ScheduleStatus.FINISHED.value]
            )
            time_finished = and_(active, CourseSchedule.end_at + grace <= now)
            ongoing = and_(
                active,
                CourseSchedule.start_at <= now,
                CourseSchedule.end_at > now,
            )

            if display_status == 3:  # 已取消
                condition = cancelled
            elif display_status == 4:  # 已完成
                condition = or_(finished, time_finished)
            elif display_status == 2:  # 上课中
                condition = ongoing
            else:  # 1 待上课
                condition = and_(
                    active,
                    CourseSchedule.end_at + grace > now,
                    or_(
                        CourseSchedule.start_at > now,
                        CourseSchedule.end_at <= now,
                    ),
                )

            base_query = base_query.where(condition)
            count_query = count_query.where(condition)

        from app.core.tenant_context import require_tenant_id

        tenant_id = require_tenant_id()
        base_query = base_query.where(CourseSchedule.tenant_id == tenant_id)
        count_query = count_query.where(CourseSchedule.tenant_id == tenant_id)

        base_query = base_query.order_by(CourseSchedule.start_at.asc())

        offset_val = (page - 1) * page_size
        base_query = base_query.offset(offset_val).limit(page_size)

        total_result = await db.execute(count_query)
        total = total_result.scalar() or 0

        result = await db.execute(base_query)
        items = list(result.scalars().all())

        return items, total

    async def find_conflicts(
        self,
        db: AsyncSession,
        *,
        classroom_id: int | None = None,
        teacher_id: int | None = None,
        start_at: datetime,
        end_at: datetime,
        exclude_id: int | None = None,
        use_lock: bool = False,
    ) -> dict:
        """检查时间冲突（同一教室或同一教师在同一时间段内是否有排期）

        Args:
            use_lock: 为 True 时对冲突查询追加
                ``SELECT ... FOR UPDATE SKIP LOCKED``。

                .. warning::
                    ``SKIP LOCKED`` 会**跳过正被其他事务持行锁的冲突行**，
                    因此它不能保证冲突检测的完整性：被跳过的真实冲突不会
                    出现在结果集中。

                    - 在 READ COMMITTED 短事务中仅用于"尝试锁定可用行"类
                      语义（如扣减 booked_count）；
                    - **SERIALIZABLE 事务中的创建冲突检查必须传 False**：
                      普通快照谓词读配合 SSI predicate lock 即可检测并发
                      插入冲突（冲突方以 40001 失败）；若传 True，被并发
                      RC 事务（预约/取消）持锁的真实冲突行会被吞掉，且 SSI
                      依赖图缺边无法以 40001 兜底，导致静默双占。

        Returns:
            dict: {
                "has_conflict": bool,
                "classroom_conflicts": list[CourseSchedule],
                "teacher_conflicts": list[CourseSchedule],
            }
        """
        from app.core.tenant_context import require_tenant_id

        conditions = [
            CourseSchedule.status == ScheduleStatus.NORMAL.value,
            CourseSchedule.start_at < end_at,
            CourseSchedule.end_at > start_at,
        ]

        tenant_id = require_tenant_id()
        conditions.append(CourseSchedule.tenant_id == tenant_id)

        if exclude_id:
            conditions.append(CourseSchedule.id != exclude_id)

        classroom_conflicts = []
        teacher_conflicts = []

        if classroom_id:
            classroom_query = select(CourseSchedule).where(
                and_(*conditions, CourseSchedule.classroom_id == classroom_id)
            )
            if use_lock:
                classroom_query = classroom_query.with_for_update(skip_locked=True)
            result = await db.execute(classroom_query)
            classroom_conflicts = list(result.scalars().all())

        if teacher_id:
            teacher_query = select(CourseSchedule).where(
                and_(*conditions, CourseSchedule.teacher_id == teacher_id)
            )
            if use_lock:
                teacher_query = teacher_query.with_for_update(skip_locked=True)
            result = await db.execute(teacher_query)
            teacher_conflicts = list(result.scalars().all())

        return {
            "has_conflict": len(classroom_conflicts) > 0 or len(teacher_conflicts) > 0,
            "classroom_conflicts": classroom_conflicts,
            "teacher_conflicts": teacher_conflicts,
        }

    async def get_by_ids_for_update(
        self,
        db: AsyncSession,
        schedule_ids: list[int],
    ) -> list[CourseSchedule]:
        """按 id 列表批量加悲观锁（去重 + id ASC + FOR UPDATE）

        F6.5：改期需一次性锁定旧/目标排期，统一按 id ASC 加锁以消除
        反向改期的死锁风险。

        注意：**不使用 SKIP LOCKED**。改期应排队等待锁，而不是跳过被
        其他事务锁定的排期（skip_locked 仅适用于"抢名额快速失败"）。
        """
        if not schedule_ids:
            return []

        from app.core.tenant_context import require_tenant_id

        unique_ids = sorted({int(schedule_id) for schedule_id in schedule_ids})
        tenant_id = require_tenant_id()

        query = select(CourseSchedule).where(
            CourseSchedule.id.in_(unique_ids),
            CourseSchedule.tenant_id == tenant_id,
        )

        query = query.order_by(CourseSchedule.id.asc()).with_for_update()
        # 与 membership/repository.py 的锁查询一致：调用方可能已用 get_by_id
        # 预读排期，若锁查询不覆盖 identity map，会拿到加锁前的 booked_count，
        # 并发改期/取消时产生丢失更新（F6.5 并发用例已复现）。
        query = query.execution_options(populate_existing=True)

        result = await db.execute(query)
        return list(result.scalars().all())

    async def increment_booked_count(
        self,
        db: AsyncSession,
        schedule_id: int,
    ) -> bool:
        """预约人数 +1（原子操作，C-2）

        使用**阻塞** `FOR UPDATE`（禁止 SKIP LOCKED）：并发请求排队等行锁，
        锁释放后 PostgreSQL 会用最新提交的数据重新评估
        ``booked_count < capacity``——余位充足时 N 个并发全部成功，
        最后名额仍只有一个成功（不超卖由该条件 + chk_schedule_capacity 保证）。

        SKIP LOCKED 在此是错误语义：目标只有一行，被锁时跳过该行会导致
        结果集为空，把"别人正在 +1"误判为"排期已满"（假满员）。
        它只适用于"从多行中抢一行"的场景（如 job_queue claim）。

        `SET LOCAL lock_timeout` 兜底防止长尾等待；超时（SQLSTATE 55P03）
        由调用方 BookingService 翻译成"请稍后重试"，不与"排期已满"混淆。
        """
        await db.execute(text("SET LOCAL lock_timeout = '3s'"))
        stmt = (
            select(CourseSchedule)
            .where(
                CourseSchedule.id == schedule_id,
                CourseSchedule.status == ScheduleStatus.NORMAL.value,
                CourseSchedule.booked_count < CourseSchedule.capacity,
            )
            .with_for_update()
        )
        result = await db.execute(stmt)
        schedule = result.scalar_one_or_none()

        if not schedule:
            return False

        schedule.booked_count += 1
        return True

    async def decrement_booked_count(
        self,
        db: AsyncSession,
        schedule_id: int,
    ) -> bool:
        """预约人数 -1（取消预约时调用）"""
        stmt = select(CourseSchedule).where(CourseSchedule.id == schedule_id).with_for_update()
        result = await db.execute(stmt)
        schedule = result.scalar_one_or_none()

        if not schedule:
            return False

        if schedule.booked_count > 0:
            schedule.booked_count -= 1
        return True
