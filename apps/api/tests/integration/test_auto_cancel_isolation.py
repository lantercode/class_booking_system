"""C-1：自动取消排期时，单个排期失败不得污染同批次其他事务。"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.core.tenant_context import set_tenant_id
from app.modules.booking.models import Booking, BookingSource, BookingStatus
from app.modules.course.models import Course, CourseType
from app.modules.membership.models import (
    CardStatus,
    MembershipCard,
    MembershipCardTransaction,
)
from app.modules.membership.service import MembershipCardService
from app.modules.schedule.models import CourseSchedule, ScheduleStatus
from app.modules.schedule.scheduler import auto_cancel_underbooked_schedules
from app.modules.tenant.models import Tenant, TenantStatus
from app.modules.user.models import User, UserStatus


@pytest.fixture
async def session_factory():
    """使用当前测试事件循环专属的连接池，避免影响后续真实 HTTP 服务器测试。"""
    engine = create_async_engine(get_settings().DATABASE_URL, pool_pre_ping=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


async def _create_two_underbooked_schedules(session_factory) -> dict:
    """在独立租户中构造两个排期，各有一个使用次卡的预约。"""
    suffix = uuid4().hex[:10]
    async with session_factory() as db:
        tenant = Tenant(
            name=f"C-1 测试租户 {suffix}",
            slug=f"c1-test-{suffix}",
            status=TenantStatus.ACTIVE.value,
            settings={"regular_min_students": 2, "regular_cancel_minutes": 90},
        )
        db.add(tenant)
        await db.flush()
        tenant_id = tenant.id
        set_tenant_id(tenant_id)

        teacher = User(
            tenant_id=tenant_id,
            phone=f"138{suffix[:8]}",
            password_hash="not-used",
            nickname="C-1 测试教师",
            platform_role="teacher",
            status=UserStatus.ACTIVE.value,
        )
        student = User(
            tenant_id=tenant_id,
            phone=f"139{suffix[:8]}",
            password_hash="not-used",
            nickname="C-1 测试学员",
            platform_role="student",
            status=UserStatus.ACTIVE.value,
        )
        course_type = CourseType(
            tenant_id=tenant_id,
            name="常规课",
            code="regular",
            min_students=2,
            cancel_before_minutes=90,
        )
        db.add_all([teacher, student, course_type])
        await db.flush()

        course = Course(
            tenant_id=tenant_id,
            name=f"C-1 测试课程 {suffix}",
            course_type_code="regular",
            duration_minutes=60,
        )
        db.add(course)
        await db.flush()

        start_at = datetime.now(UTC) + timedelta(minutes=30)
        schedules = [
            CourseSchedule(
                tenant_id=tenant_id,
                course_id=course.id,
                teacher_id=teacher.id,
                start_at=start_at + timedelta(minutes=index * 5),
                end_at=start_at + timedelta(minutes=index * 5) + timedelta(hours=1),
                capacity=10,
                booked_count=1,
                status=ScheduleStatus.NORMAL.value,
            )
            for index in range(2)
        ]
        db.add_all(schedules)
        await db.flush()

        cards = [
            MembershipCard(
                tenant_id=tenant_id,
                student_id=student.id,
                card_type="count",
                card_no=MembershipCard.generate_card_no(),
                total_credits=10,
                used_credits=1,
                valid_from=datetime.now(UTC) - timedelta(days=1),
                expire_at=datetime.now(UTC) + timedelta(days=30),
                status=CardStatus.ACTIVE.value,
            )
            for _ in range(2)
        ]
        db.add_all(cards)
        await db.flush()

        bookings = [
            Booking(
                tenant_id=tenant_id,
                schedule_id=schedules[index].id,
                student_id=student.id,
                status=BookingStatus.BOOKED.value,
                source=BookingSource.SELF.value,
                membership_card_id=cards[index].id,
            )
            for index in range(2)
        ]
        db.add_all(bookings)
        await db.flush()
        await db.commit()

        return {
            "tenant_id": tenant_id,
            "tenant_settings": tenant.settings,
            "teacher_id": teacher.id,
            "student_id": student.id,
            "course_type_id": course_type.id,
            "course_id": course.id,
            "schedule_ids": [schedule.id for schedule in schedules],
            "card_ids": [card.id for card in cards],
            "booking_ids": [booking.id for booking in bookings],
            "booking_to_schedule": {
                bookings[index].id: schedules[index].id for index in range(2)
            },
            "booking_to_card": {bookings[index].id: cards[index].id for index in range(2)},
        }


async def _cleanup(data: dict, session_factory) -> None:
    set_tenant_id(data["tenant_id"])
    try:
        async with session_factory() as db:
            await db.execute(
                delete(MembershipCardTransaction).where(
                    MembershipCardTransaction.card_id.in_(data["card_ids"])
                )
            )
            await db.execute(delete(Booking).where(Booking.id.in_(data["booking_ids"])))
            await db.execute(
                delete(MembershipCard).where(MembershipCard.id.in_(data["card_ids"]))
            )
            await db.execute(
                delete(CourseSchedule).where(CourseSchedule.id.in_(data["schedule_ids"]))
            )
            await db.execute(delete(Course).where(Course.id == data["course_id"]))
            await db.execute(delete(CourseType).where(CourseType.id == data["course_type_id"]))
            await db.execute(
                delete(User).where(User.id.in_([data["teacher_id"], data["student_id"]]))
            )
            await db.execute(delete(Tenant).where(Tenant.id == data["tenant_id"]))
            await db.commit()
    finally:
        set_tenant_id(None)


@pytest.mark.asyncio
async def test_failed_schedule_changes_are_not_committed_by_next_schedule(
    monkeypatch, session_factory
):
    """第一个排期退课失败后，其预约和人数仍应保持原状，第二个正常取消。"""
    data = await _create_two_underbooked_schedules(session_factory)
    original_restore_credit = MembershipCardService.restore_credit
    failed_booking_id = None

    async def fail_first_restore(self, db, **kwargs):
        nonlocal failed_booking_id
        if failed_booking_id is None:
            failed_booking_id = kwargs["booking_id"]
            raise RuntimeError("C-1 故障注入：首次退课失败")
        return await original_restore_credit(self, db, **kwargs)

    try:
        monkeypatch.setattr(MembershipCardService, "restore_credit", fail_first_restore)
        monkeypatch.setattr("app.modules.schedule.scheduler.SessionLocal", session_factory)
        monkeypatch.setattr(
            "app.modules.schedule.scheduler._get_active_tenants",
            lambda: _active_tenant(data),
        )
        await auto_cancel_underbooked_schedules()

        assert failed_booking_id is not None
        success_booking_id = next(
            booking_id
            for booking_id in data["booking_ids"]
            if booking_id != failed_booking_id
        )
        failed_schedule_id = data["booking_to_schedule"][failed_booking_id]
        success_schedule_id = data["booking_to_schedule"][success_booking_id]
        failed_card_id = data["booking_to_card"][failed_booking_id]
        success_card_id = data["booking_to_card"][success_booking_id]

        async with session_factory() as db:
            set_tenant_id(data["tenant_id"])
            failed_schedule = await db.get(CourseSchedule, failed_schedule_id)
            success_schedule = await db.get(CourseSchedule, success_schedule_id)
            failed_booking = await db.get(Booking, failed_booking_id)
            success_booking = await db.get(Booking, success_booking_id)
            failed_card = await db.get(MembershipCard, failed_card_id)
            success_card = await db.get(MembershipCard, success_card_id)

        actual = {
            "failed_schedule_status": failed_schedule.status,
            "failed_schedule_booked_count": failed_schedule.booked_count,
            "failed_booking_status": failed_booking.status,
            "failed_card_used_credits": failed_card.used_credits,
            "success_schedule_status": success_schedule.status,
            "success_schedule_booked_count": success_schedule.booked_count,
            "success_booking_status": success_booking.status,
            "success_card_used_credits": success_card.used_credits,
        }
        expected = {
            "failed_schedule_status": ScheduleStatus.NORMAL.value,
            "failed_schedule_booked_count": 1,
            "failed_booking_status": BookingStatus.BOOKED.value,
            "failed_card_used_credits": 1,
            "success_schedule_status": ScheduleStatus.CANCELLED.value,
            "success_schedule_booked_count": 0,
            "success_booking_status": BookingStatus.CANCELLED.value,
            "success_card_used_credits": 0,
        }
        assert actual == expected
    finally:
        await _cleanup(data, session_factory)


async def _active_tenant(data: dict):
    return [SimpleNamespace(id=data["tenant_id"], settings=data["tenant_settings"])]
