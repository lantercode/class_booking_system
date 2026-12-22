"""异常文本外泄回归：用户可见消息不得包含内部异常原文 / 类名 / 堆栈。

覆盖三处曾经把 ``{e}`` 拼进用户文案的点：
- ScheduleService.cancel_schedule（会员卡恢复次数失败 → BusinessException(500)）
- BookingService.admin_cancel_booking / _do_cancel_booking（同语义）
- ScheduleService.batch_delete_schedules（errors 字段直接回前端）

断言口径：注入带唯一标记的内部异常，用户可见文本里不得出现该标记、
异常类名、``Traceback``、栈帧片段；同时固定文案前缀仍保留（不改变语义）。

运行方式：
    cd apps/api
    TEST_DATABASE_URL=postgresql+asyncpg://dance:dance_dev_pass@localhost:5432/dance_saas_test \
        PYTHONPATH=src .venv/bin/python -m pytest tests/integration/test_internal_error_message_leak.py -q
"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.core.exceptions import BusinessException
from app.core.tenant_context import set_tenant_id
from app.modules.booking.models import Booking, BookingSource, BookingStatus
from app.modules.booking.service import BookingService
from app.modules.course.models import Course
from app.modules.membership.models import CardStatus, MembershipCard, MembershipCardTransaction
from app.modules.membership.service import MembershipCardService
from app.modules.schedule.models import CourseSchedule, ScheduleStatus
from app.modules.schedule.repository import ScheduleRepository
from app.modules.schedule.service import ScheduleService
from app.modules.tenant.models import Tenant, TenantStatus
from app.modules.user.models import User, UserStatus

# 内部异常里塞入的"机密"标记：一旦回显到用户消息即为泄露
LEAK_MARKER = "internal_sqlstate_23505_stackframe_LEAK"

FORBIDDEN_FRAGMENTS = (
    LEAK_MARKER,
    "Traceback",
    "RuntimeError",
    'File "',
    "psycopg",
    "asyncpg",
)


def _assert_no_internal_text(message: str) -> None:
    for fragment in FORBIDDEN_FRAGMENTS:
        assert fragment not in message, f"用户可见消息泄露内部信息 {fragment!r}: {message}"


@pytest.fixture
async def session_factory():
    engine = create_async_engine(get_settings().DATABASE_URL, pool_pre_ping=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


async def _build_data(session_factory, *, booked_count: int = 1) -> dict:
    """独立租户 + 教师 + 课程 + 排期 + 学员卡 + 1 个 BOOKED 预约。"""
    suffix = uuid4().hex[:10]
    async with session_factory() as db:
        tenant = Tenant(
            name=f"异常外泄测试租户 {suffix}",
            slug=f"leak-test-{suffix}",
            status=TenantStatus.ACTIVE.value,
            settings={"booking_cancel_minutes": 90, "regular_min_students": 4},
        )
        db.add(tenant)
        await db.flush()
        tenant_id = tenant.id
        set_tenant_id(tenant_id)

        teacher = User(
            tenant_id=tenant_id,
            phone=f"136{suffix[:8]}",
            password_hash="not-used",
            nickname="测试教师",
            platform_role="teacher",
            status=UserStatus.ACTIVE.value,
        )
        student = User(
            tenant_id=tenant_id,
            phone=f"135{suffix[:8]}",
            password_hash="not-used",
            nickname="测试学员",
            platform_role="student",
            status=UserStatus.ACTIVE.value,
        )
        db.add_all([teacher, student])
        await db.flush()

        course = Course(
            tenant_id=tenant_id,
            name=f"异常外泄测试课程 {suffix}",
            duration_minutes=60,
        )
        db.add(course)
        await db.flush()

        start_at = datetime.now(UTC) + timedelta(hours=3)
        schedule = CourseSchedule(
            tenant_id=tenant_id,
            course_id=course.id,
            teacher_id=teacher.id,
            start_at=start_at,
            end_at=start_at + timedelta(hours=1),
            capacity=10,
            booked_count=booked_count,
            status=ScheduleStatus.NORMAL.value,
        )
        db.add(schedule)
        await db.flush()

        card = MembershipCard(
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
        db.add(card)
        await db.flush()

        booking = Booking(
            tenant_id=tenant_id,
            schedule_id=schedule.id,
            student_id=student.id,
            status=BookingStatus.BOOKED.value,
            source=BookingSource.SELF.value,
            membership_card_id=card.id,
        )
        db.add(booking)
        await db.flush()
        await db.commit()

        return {
            "tenant_id": tenant_id,
            "teacher_id": teacher.id,
            "student_id": student.id,
            "course_id": course.id,
            "schedule_id": schedule.id,
            "card_id": card.id,
            "booking_id": booking.id,
        }


async def _cleanup(data: dict, session_factory) -> None:
    set_tenant_id(data["tenant_id"])
    try:
        async with session_factory() as db:
            await db.execute(
                delete(MembershipCardTransaction).where(
                    MembershipCardTransaction.card_id == data["card_id"]
                )
            )
            await db.execute(delete(Booking).where(Booking.id == data["booking_id"]))
            await db.execute(delete(MembershipCard).where(MembershipCard.id == data["card_id"]))
            await db.execute(
                delete(CourseSchedule).where(CourseSchedule.id == data["schedule_id"])
            )
            await db.execute(delete(Course).where(Course.id == data["course_id"]))
            await db.execute(
                delete(User).where(User.id.in_([data["teacher_id"], data["student_id"]]))
            )
            await db.execute(delete(Tenant).where(Tenant.id == data["tenant_id"]))
            await db.commit()
    finally:
        set_tenant_id(None)


def _fail_restore(monkeypatch) -> None:
    """让 restore_credit 抛出带内部标记的异常（模拟 DB / 底层故障）。"""

    async def _boom(self, *args, **kwargs):
        raise RuntimeError(f"asyncpg.exceptions.UniqueViolationError {LEAK_MARKER}")

    monkeypatch.setattr(MembershipCardService, "restore_credit", _boom)


@pytest.mark.asyncio
async def test_schedule_cancel_message_has_no_internal_text(
    session_factory, monkeypatch
):
    """cancel_schedule：用户消息为固定文案，异常详情只进 logger。"""
    data = await _build_data(session_factory)
    _fail_restore(monkeypatch)
    try:
        async with session_factory() as session:
            set_tenant_id(data["tenant_id"])
            with pytest.raises(BusinessException) as exc_info:
                await ScheduleService().cancel_schedule(
                    session,
                    schedule_id=data["schedule_id"],
                    cancel_reason="测试取消",
                    operator_id=0,
                )
            message = str(exc_info.value)
            assert exc_info.value.code == 500
            assert "会员卡恢复次数失败" in message
            assert "取消排期操作已撤销" in message
            _assert_no_internal_text(message)
    finally:
        await _cleanup(data, session_factory)


@pytest.mark.asyncio
async def test_booking_cancel_message_has_no_internal_text(
    session_factory, monkeypatch
):
    """admin_cancel_booking：用户消息为固定文案，异常详情只进 logger。"""
    data = await _build_data(session_factory)
    _fail_restore(monkeypatch)
    try:
        async with session_factory() as session:
            set_tenant_id(data["tenant_id"])
            with pytest.raises(BusinessException) as exc_info:
                await BookingService().admin_cancel_booking(
                    session,
                    booking_id=data["booking_id"],
                    operator_id=0,
                    reason="测试取消",
                )
            message = str(exc_info.value)
            assert exc_info.value.code == 500
            assert "会员卡恢复次数失败" in message
            assert "取消预约操作已撤销" in message
            _assert_no_internal_text(message)
    finally:
        await _cleanup(data, session_factory)


@pytest.mark.asyncio
async def test_batch_delete_errors_have_no_internal_text(
    session_factory, monkeypatch
):
    """batch_delete_schedules：errors 直接回前端，故只允许固定文案。"""
    data = await _build_data(session_factory, booked_count=0)

    async def _boom(self, *args, **kwargs):
        raise RuntimeError(f"asyncpg.exceptions.ForeignKeyViolationError {LEAK_MARKER}")

    monkeypatch.setattr(ScheduleRepository, "delete", _boom)
    try:
        async with session_factory() as session:
            set_tenant_id(data["tenant_id"])
            result = await ScheduleService().batch_delete_schedules(
                session,
                schedule_ids=[data["schedule_id"]],
                tenant_id=data["tenant_id"],
            )

        assert result["failed_ids"] == [data["schedule_id"]]
        assert len(result["errors"]) == 1
        error_text = result["errors"][0]
        assert f"排期 {data['schedule_id']} 删除失败" in error_text
        _assert_no_internal_text(error_text)
    finally:
        await _cleanup(data, session_factory)
