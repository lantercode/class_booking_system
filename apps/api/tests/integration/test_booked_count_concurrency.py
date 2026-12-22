"""C-2 名额递增并发测试（Repository 层，真实 PostgreSQL）

背景：increment_booked_count 历史上使用 FOR UPDATE SKIP LOCKED，
目标行被其他事务持锁时会被静默跳过 → 结果集为空 → 上层误判"排期已满"
（余位充足时并发预约也会失败，即"假满员"）。

修复后语义（本文件固化的验收标准）：
- AC-1：余位充足（capacity=10, booked=2）时，5 个并发递增**全部成功**，
  最终 booked_count=7。
- AC-2：仅剩 1 个名额（capacity=10, booked=9）时，5 个并发递增**恰好 1 个成功**，
  最终 booked_count=10，不超卖。
- AC-3：已满（booked=capacity）时递增返回 False，计数不变。

并发模型：每个协程独立 AsyncSession（独立连接、独立事务），
asyncio.gather 并发执行 increment_booked_count + commit。
"""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.core.tenant_context import set_tenant_id
from app.modules.course.models import Course
from app.modules.schedule.models import CourseSchedule, ScheduleStatus
from app.modules.schedule.repository import ScheduleRepository
from app.modules.tenant.models import Tenant
from app.modules.user.models import User

TENANT_SLUG = "dance-school"
SEED_TEACHER_PHONE = "13800138001"
BASE_DAY = datetime(2099, 9, 1, 10, 0, tzinfo=UTC)


@pytest.fixture(scope="session")
async def shared_data():
    """session 级：解析种子 tenant/teacher，并创建测试专用课程。

    种子数据（tests/conftest.py）只初始化租户、角色与用户，不含课程，
    因此这里自建课程并在 teardown 清理，避免依赖其他测试的残留数据。
    """
    settings = get_settings()
    engine = create_async_engine(
        settings.DATABASE_URL, echo=False, pool_size=3, max_overflow=5, pool_pre_ping=True
    )
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        tenant_id = (
            await session.execute(select(Tenant).where(Tenant.slug == TENANT_SLUG))
        ).scalar_one().id
        teacher_id = (
            await session.execute(select(User).where(User.phone == SEED_TEACHER_PHONE))
        ).scalar_one().id
        course = Course(
            tenant_id=tenant_id,
            name=f"C-2 并发测试课程 {uuid4().hex[:8]}",
            duration_minutes=60,
        )
        session.add(course)
        await session.commit()
        course_id = course.id
    data = {"tenant_id": tenant_id, "teacher_id": teacher_id, "course_id": course_id}
    yield data

    # 兜底清理：测试排期 + 本 fixture 创建的课程
    async with session_factory() as session:
        set_tenant_id(tenant_id)
        await session.execute(
            delete(CourseSchedule).where(CourseSchedule.course_id == course_id)
        )
        await session.execute(delete(Course).where(Course.id == course_id))
        await session.commit()
    await engine.dispose()


@pytest.fixture(scope="function")
async def sf():
    """function 级 engine + session_factory（连接池 ≥ 并发数）。"""
    settings = get_settings()
    engine = create_async_engine(
        settings.DATABASE_URL, echo=False, pool_size=8, max_overflow=4, pool_pre_ping=True
    )
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    yield session_factory
    await engine.dispose()


async def _make_schedule(sf, data: dict, *, capacity: int, booked_count: int, hour: int) -> int:
    """直接插入一条测试排期并提交，返回 schedule_id。"""
    async with sf() as session:
        set_tenant_id(data["tenant_id"])
        schedule = CourseSchedule(
            tenant_id=data["tenant_id"],
            course_id=data["course_id"],
            teacher_id=data["teacher_id"],
            classroom_id=None,
            start_at=BASE_DAY + timedelta(hours=hour),
            end_at=BASE_DAY + timedelta(hours=hour + 1),
            capacity=capacity,
            booked_count=booked_count,
            status=ScheduleStatus.NORMAL.value,
        )
        session.add(schedule)
        await session.commit()
        return schedule.id


async def _increment(sf, tenant_id: int, schedule_id: int) -> bool:
    """独立会话执行一次递增并提交，模拟一个并发预约请求。"""
    async with sf() as session:
        set_tenant_id(tenant_id)
        success = await ScheduleRepository().increment_booked_count(session, schedule_id)
        await session.commit()
        return success


async def _read_booked_count(sf, tenant_id: int, schedule_id: int) -> int:
    async with sf() as session:
        set_tenant_id(tenant_id)
        return (
            await session.execute(
                select(CourseSchedule.booked_count).where(CourseSchedule.id == schedule_id)
            )
        ).scalar_one()


async def _cleanup(sf, tenant_id: int, schedule_ids: list[int]) -> None:
    async with sf() as session:
        set_tenant_id(tenant_id)
        await session.execute(
            delete(CourseSchedule).where(CourseSchedule.id.in_(schedule_ids))
        )
        await session.commit()


class TestIncrementBookedCountConcurrency:
    """C-2：余位充足不再假满员；最后名额仍不超卖。"""

    async def test_five_concurrent_increments_all_succeed_with_available_seats(
        self, shared_data, sf
    ):
        """AC-1：capacity=10, booked=2，5 并发全部成功，最终 booked=7。"""
        schedule_id = await _make_schedule(
            sf, shared_data, capacity=10, booked_count=2, hour=0
        )
        try:
            results = await asyncio.gather(
                *[
                    _increment(sf, shared_data["tenant_id"], schedule_id)
                    for _ in range(5)
                ]
            )
            assert all(results), (
                f"余位充足时 5 个并发递增必须全部成功（SKIP LOCKED 会导致假满员），实际: {results}"
            )
            assert (
                await _read_booked_count(sf, shared_data["tenant_id"], schedule_id) == 7
            )
        finally:
            await _cleanup(sf, shared_data["tenant_id"], [schedule_id])

    async def test_last_seat_only_one_succeeds(self, shared_data, sf):
        """AC-2：capacity=10, booked=9，5 并发恰好 1 个成功，最终 booked=10。"""
        schedule_id = await _make_schedule(
            sf, shared_data, capacity=10, booked_count=9, hour=2
        )
        try:
            results = await asyncio.gather(
                *[
                    _increment(sf, shared_data["tenant_id"], schedule_id)
                    for _ in range(5)
                ]
            )
            assert sum(results) == 1, (
                f"最后 1 个名额必须恰好 1 个成功，实际成功 {sum(results)} 个: {results}"
            )
            assert (
                await _read_booked_count(sf, shared_data["tenant_id"], schedule_id) == 10
            )
        finally:
            await _cleanup(sf, shared_data["tenant_id"], [schedule_id])

    async def test_full_schedule_returns_false(self, shared_data, sf):
        """AC-3：已满排期递增返回 False，计数不变。"""
        schedule_id = await _make_schedule(
            sf, shared_data, capacity=10, booked_count=10, hour=4
        )
        try:
            success = await _increment(sf, shared_data["tenant_id"], schedule_id)
            assert success is False
            assert (
                await _read_booked_count(sf, shared_data["tenant_id"], schedule_id) == 10
            )
        finally:
            await _cleanup(sf, shared_data["tenant_id"], [schedule_id])
