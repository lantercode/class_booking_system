"""C-4：auto_cancel_underbooked_schedules 不得回溯取消「已开始」的排期。

背景：取消条件 ``start_at - cancel_before_minutes <= now`` 对历史上早已开课、
但状态仍是 NORMAL 的排期同样成立，若不添加下界，定时任务会回溯取消已开始的课
并触发退课 / 退课时。修复方式：追加 ``start_at > now``。

覆盖：
- 已开始但未结束 + 人数不足 → 不取消（DB 仍 NORMAL）
- 未开始 + 人数不足 → 正常取消（回归，cancel_schedule 被调用一次）
- 未开始 + 人数充足 → 不取消（回归，min_students 判定不受下界影响）

运行方式：
    cd apps/api
    TEST_DATABASE_URL=postgresql+asyncpg://dance:dance_dev_pass@localhost:5432/dance_saas_test \
        PYTHONPATH=src .venv/bin/python -m pytest tests/integration/test_auto_cancel_start_at_guard.py -q
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.core.tenant_context import set_tenant_id
from app.modules.course.models import Course, CourseType
from app.modules.schedule.models import CourseSchedule, ScheduleStatus
from app.modules.schedule.scheduler import auto_cancel_underbooked_schedules
from app.modules.tenant.models import Tenant, TenantStatus
from app.modules.user.models import User, UserStatus


@pytest.fixture
async def session_factory():
    """当前测试事件循环专属的连接池。"""
    engine = create_async_engine(get_settings().DATABASE_URL, pool_pre_ping=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


async def _build_data(session_factory) -> dict:
    """构造独立租户 + 常规课类型 + 1 已开始排期 + 2 未开始排期。"""
    suffix = uuid4().hex[:10]
    now = datetime.now(UTC)
    async with session_factory() as db:
        tenant = Tenant(
            name=f"C-4 测试租户 {suffix}",
            slug=f"c4-test-{suffix}",
            status=TenantStatus.ACTIVE.value,
            settings={"regular_min_students": 4, "regular_cancel_minutes": 90},
        )
        db.add(tenant)
        await db.flush()
        tenant_id = tenant.id
        set_tenant_id(tenant_id)

        teacher = User(
            tenant_id=tenant_id,
            phone=f"137{suffix[:8]}",
            password_hash="not-used",
            nickname="C-4 测试教师",
            platform_role="teacher",
            status=UserStatus.ACTIVE.value,
        )
        course_type = CourseType(
            tenant_id=tenant_id,
            name="常规课",
            code="regular",
            min_students=4,
            cancel_before_minutes=90,
        )
        db.add_all([teacher, course_type])
        await db.flush()

        course = Course(
            tenant_id=tenant_id,
            name=f"C-4 测试课程 {suffix}",
            course_type_code="regular",
            duration_minutes=60,
        )
        db.add(course)
        await db.flush()

        def _schedule(start_at: datetime, booked_count: int) -> CourseSchedule:
            return CourseSchedule(
                tenant_id=tenant_id,
                course_id=course.id,
                teacher_id=teacher.id,
                start_at=start_at,
                end_at=start_at + timedelta(hours=1),
                capacity=10,
                booked_count=booked_count,
                status=ScheduleStatus.NORMAL.value,
            )

        started = _schedule(now - timedelta(minutes=10), booked_count=0)  # 已开始，人数不足
        upcoming = _schedule(now + timedelta(minutes=30), booked_count=0)  # 未开始，人数不足
        enough = _schedule(now + timedelta(minutes=40), booked_count=5)  # 未开始，人数充足
        db.add_all([started, upcoming, enough])
        await db.flush()
        await db.commit()

        return {
            "tenant_id": tenant_id,
            "tenant_settings": tenant.settings,
            "teacher_id": teacher.id,
            "course_type_id": course_type.id,
            "course_id": course.id,
            "started_id": started.id,
            "upcoming_id": upcoming.id,
            "enough_id": enough.id,
            "schedule_ids": [started.id, upcoming.id, enough.id],
        }


async def _cleanup(data: dict, session_factory) -> None:
    set_tenant_id(data["tenant_id"])
    try:
        async with session_factory() as db:
            await db.execute(
                delete(CourseSchedule).where(CourseSchedule.id.in_(data["schedule_ids"]))
            )
            await db.execute(delete(Course).where(Course.id == data["course_id"]))
            await db.execute(delete(CourseType).where(CourseType.id == data["course_type_id"]))
            await db.execute(delete(User).where(User.id == data["teacher_id"]))
            await db.execute(delete(Tenant).where(Tenant.id == data["tenant_id"]))
            await db.commit()
    finally:
        set_tenant_id(None)


async def _status_of(session_factory, data: dict, schedule_id: int) -> int:
    async with session_factory() as db:
        set_tenant_id(data["tenant_id"])
        result = await db.execute(
            select(CourseSchedule.status).where(CourseSchedule.id == schedule_id)
        )
        return result.scalar_one()


async def _active_tenant(data: dict):
    return [SimpleNamespace(id=data["tenant_id"], settings=data["tenant_settings"])]


@pytest.mark.asyncio
async def test_started_schedule_is_not_cancelled(session_factory, monkeypatch):
    """已开始（未结束）且人数不足的排期不被取消；未开始的仍正常取消。"""
    data = await _build_data(session_factory)

    cancel_mock = AsyncMock()
    fake_schedule_service = MagicMock()
    fake_schedule_service.cancel_schedule = cancel_mock

    try:
        monkeypatch.setattr(
            "app.modules.schedule.scheduler.SessionLocal", session_factory
        )
        monkeypatch.setattr(
            "app.modules.schedule.scheduler._get_active_tenants",
            lambda: _active_tenant(data),
        )
        monkeypatch.setattr(
            "app.modules.schedule.scheduler.schedule_service", fake_schedule_service
        )

        await auto_cancel_underbooked_schedules()

        cancelled_ids = [call.kwargs["schedule_id"] for call in cancel_mock.await_args_list]
        assert cancelled_ids == [data["upcoming_id"]], (
            f"只应取消未开始且人数不足的排期，实际取消: {cancelled_ids}"
        )
        # 已开始的排期保持 NORMAL（未被回溯取消）
        assert (
            await _status_of(session_factory, data, data["started_id"])
            == ScheduleStatus.NORMAL.value
        )
        # 人数充足的排期不取消
        assert (
            await _status_of(session_factory, data, data["enough_id"])
            == ScheduleStatus.NORMAL.value
        )
    finally:
        await _cleanup(data, session_factory)
