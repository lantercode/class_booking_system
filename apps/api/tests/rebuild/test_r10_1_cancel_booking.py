"""R10-1：影子重建 _do_cancel_booking。

目标：闭卷重写取消预约的状态校验、名额回补、扣次回补、幂等键与事务边界。

验收：
1. 取消后排期 booked_count +1
2. 已取消/已签到/已完成的不可再取消
3. 并发取消同一条预约只有一个成功

真实实现：modules/booking/service.py:471-548
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.tenant_context import set_tenant_id
from app.modules.booking.models import Booking, BookingSource, BookingStatus
from app.modules.course.models import Course
from app.modules.schedule.models import CourseSchedule


# ---------------------------------------------------------------------------
# 影子实现（闭卷写，对照真实 service.py:471-548）
# ---------------------------------------------------------------------------


async def shadow_do_cancel(
    db: AsyncSession,
    *,
    booking_id: int,
    tenant_id: int,
) -> str:
    """影子版取消预约。

    6 步：FOR UPDATE → 锁后重检 → 标 CANCELLED → decrement_booked_count → restore_credit(幂等) → 同事务 commit。
    """
    from app.core.exceptions import BusinessException, NotFoundException
    from app.modules.booking.repository import BookingRepository
    from app.modules.schedule.repository import ScheduleRepository

    booking_repo = BookingRepository()
    schedule_repo = ScheduleRepository()

    # 1. FOR UPDATE 锁行
    locked = await booking_repo.get_by_id_for_update(db, booking_id)
    if locked is None:
        raise NotFoundException("预约不存在")

    # 2. 锁后重检 status（等待锁期间另一并发取消可能已完成）
    if locked.status == BookingStatus.CANCELLED.value:
        raise BusinessException("预约已取消")
    if locked.status in {BookingStatus.CHECKED_IN.value, BookingStatus.COMPLETED.value}:
        raise BusinessException("已签到/已完成的预约无法取消")

    # 3. 标记 CANCELLED
    locked.status = BookingStatus.CANCELLED.value

    # 4. 名额回补（booked_count - 1）
    await schedule_repo.decrement_booked_count(db, locked.schedule_id)

    # 5. 扣次回补（幂等键防重复回补）
    if locked.membership_card_id:
        from app.modules.membership_card.service import membership_card_service

        try:
            await membership_card_service.restore_credit(
                db,
                card_id=locked.membership_card_id,
                tenant_id=tenant_id,
                booking_id=locked.id,
                idempotency_key=f"booking_{locked.id}_restore",
            )
        except Exception as e:
            raise BusinessException(f"会员卡恢复次数失败: {e}")

    # 6. 同事务 commit
    await db.commit()
    return "ok"


# ---------------------------------------------------------------------------
# 测试数据种子 + 夹具
# ---------------------------------------------------------------------------


@pytest.fixture(scope="function")
async def sf():
    from app.core.config import get_settings

    settings = get_settings()
    engine = create_async_engine(
        settings.DATABASE_URL, echo=False, pool_size=2, max_overflow=3, pool_pre_ping=True
    )
    session_factory = async_sessionmaker(
        bind=engine, class_=AsyncSession, expire_on_commit=False
    )
    yield session_factory
    await engine.dispose()


@pytest.fixture(scope="function")
async def seeded(sf):
    """function-scoped 种子：租户已有，创建 course + schedule + booking（可选 membership_card）。"""
    from app.modules.tenant.models import Tenant
    from app.modules.user.models import User

    async with sf() as db:
        tenant = (await db.execute(select(Tenant).limit(1))).scalar_one()
        tenant_id = tenant.id
        set_tenant_id(tenant_id)

        # 取一个用户作为 student
        student = (await db.execute(select(User).limit(1))).scalar_one()

        # 建 course
        course = Course(
            tenant_id=tenant_id,
            name=f"R10-1课程-{uuid.uuid4().hex[:6]}",
            duration_minutes=60,
        )
        db.add(course)
        await db.flush()

        # 取一个用户作为 teacher
        teacher = (await db.execute(select(User).offset(1).limit(1))).scalar_one()

        # 建 schedule（booked_count=1，capacity=10）
        start = datetime.now(UTC) + timedelta(days=3)
        schedule = CourseSchedule(
            tenant_id=tenant_id,
            course_id=course.id,
            teacher_id=teacher.id,
            start_at=start,
            end_at=start + timedelta(minutes=60),
            capacity=10,
            booked_count=1,
        )
        db.add(schedule)
        await db.flush()

        # 建 booking（BOOkED 状态）
        booking = Booking(
            tenant_id=tenant_id,
            schedule_id=schedule.id,
            student_id=student.id,
            status=BookingStatus.BOOKED.value,
            source=BookingSource.SELF.value,
        )
        db.add(booking)
        await db.flush()
        booking_id = booking.id

        await db.commit()

    return {
        "tenant_id": tenant_id,
        "course_id": course.id,
        "schedule_id": schedule.id,
        "booking_id": booking_id,
        "student_id": student.id,
    }


# ---------------------------------------------------------------------------
# 测试用例
# ---------------------------------------------------------------------------


async def test_cancel_then_booked_count_restored(sf, seeded):
    """取消后排期 booked_count 应回到 0。"""
    set_tenant_id(seeded["tenant_id"])
    booking_id = seeded["booking_id"]

    async with sf() as db:
        await shadow_do_cancel(db, booking_id=booking_id, tenant_id=seeded["tenant_id"])
        await db.commit()

    async with sf() as db:
        booking = await db.get(Booking, booking_id)
        assert booking.status == BookingStatus.CANCELLED.value, (
            f"取消后状态应为 CANCELLED，实际 {booking.status}"
        )
        cnt = (
            await db.execute(
                text("SELECT booked_count FROM course_schedules WHERE id = :sid"),
                {"sid": seeded["schedule_id"]},
            )
        ).scalar()
        assert cnt == 0, f"booked_count 应回补到 0，实际 {cnt}"


async def test_cancelled_cannot_cancel_again(sf, seeded):
    """已取消的预约再取消应被拒绝。"""
    set_tenant_id(seeded["tenant_id"])
    booking_id = seeded["booking_id"]

    # 第一次取消
    async with sf() as db:
        await shadow_do_cancel(db, booking_id=booking_id, tenant_id=seeded["tenant_id"])
        await db.commit()

    # 第二次取消 → 应拒绝
    from app.core.exceptions import BusinessException

    async with sf() as db:
        with pytest.raises(BusinessException):
            await shadow_do_cancel(db, booking_id=booking_id, tenant_id=seeded["tenant_id"])


async def test_concurrent_cancel_only_one_succeeds(sf, seeded):
    """两个 Worker 并发取消同一条预约，只有一个成功。"""
    set_tenant_id(seeded["tenant_id"])
    booking_id = seeded["booking_id"]
    tid = seeded["tenant_id"]

    success_count = 0
    errors = []

    async def cancel():
        nonlocal success_count
        try:
            async with sf() as db2:
                set_tenant_id(tid)
                await shadow_do_cancel(db2, booking_id=booking_id, tenant_id=tid)
                await db2.commit()
                success_count += 1
        except Exception as e:
            errors.append(str(e))

    await asyncio.gather(cancel(), cancel())

    assert success_count == 1, (
        f"并发取消应只有一个成功，实际成功 {success_count}，错误 {errors}"
    )
