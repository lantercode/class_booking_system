"""R07-2 影子重建：increment_booked_count 的锁与条件更新。

训练规则（见 00-learning-roadmap.md §9 / day07.md §6.1）：
- 只允许修改 shadow_increment_booked_count 的函数体；
- 写之前不要打开 src/app/modules/schedule/repository.py；
- 四个用例全部通过后，再对照真实实现记录差异。

运行方式（在 apps/api 下）：
    TEST_DATABASE_URL=... PYTHONPATH=src .venv/bin/python -m pytest \
        tests/rebuild/test_r07_2_increment_booked_count.py -q
"""

import asyncio
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenant_context import set_tenant_id
from app.modules.schedule.models import CourseSchedule, ScheduleStatus
from app.modules.schedule.repository import ScheduleRepository
from tests.membership_support import (
    cleanup,
    create_course,
    create_schedule,
    db_factory,
    fetch_schedule,
    future_start,
    get_seed_ids,
)


@asynccontextmanager
async def session_for(factory, tenant_id: int):
    """每个会话显式设置租户上下文，否则 ORM 自动注入拿不到 tenant_id。"""
    async with factory() as session:
        set_tenant_id(tenant_id)
        yield session


async def shadow_increment_booked_count(db: AsyncSession, schedule_id: int) -> bool:
    """TODO(你)：闭卷重写「占名额」。

    契约（与真实实现语义一致）：
    1. 一条 SELECT 同时完成：定位排期、校验状态为 NORMAL、校验 booked_count < capacity；
    2. 锁行为必须支持高并发抢最后一名额时「快速失败，不排队」；
    3. 查到行后 booked_count += 1；
    4. 不 commit —— 事务边界由调用方决定；
    5. 查不到（已满/已取消/不存在）返回 False，不抛异常。

    提示（卡住再看）：
    - 条件放进 WHERE，而不是查出来再用 if 判断；
    - SQLAlchemy 2.0 的 select(...).with_for_update(...) 有相关参数。
    """
    stmt = (
        select(CourseSchedule)
        .where(
            CourseSchedule.id == schedule_id,
            CourseSchedule.status == ScheduleStatus.NORMAL.value,
            CourseSchedule.booked_count < CourseSchedule.capacity,
        ).with_for_update(skip_locked=True)
    )
    result = await db.execute(stmt)
    schedule = result.scalar_one_or_none()
    if not schedule:
        return False

    schedule.booked_count += 1
    return True


@pytest.fixture(scope="function")
async def env():
    async with db_factory() as factory:
        ids = await get_seed_ids(factory)
        yield factory, ids


async def _force_schedule_state(factory, tenant_id: int, schedule_id: int, **fields):
    async with session_for(factory, tenant_id) as db:
        schedule = (
            await db.execute(
                select(CourseSchedule).where(CourseSchedule.id == schedule_id)
            )
        ).scalar_one()
        for key, value in fields.items():
            setattr(schedule, key, value)
        await db.commit()


async def _shadow_worker(factory, tenant_id: int, schedule_id: int) -> bool:
    async with session_for(factory, tenant_id) as db:
        result = await shadow_increment_booked_count(db, schedule_id)
        await db.commit()
        return result


@pytest.mark.asyncio
async def test_shadow_matches_real_when_slot_available(env):
    """差分：名额可用时，影子实现与真实实现结果一致。"""
    factory, ids = env
    tenant_id = ids["tenant_id"]
    course_id = await create_course(factory, tenant_id)
    real_id = await create_schedule(
        factory,
        tenant_id,
        course_id=course_id,
        teacher_id=ids["teacher_id"],
        start_at=future_start(3),
        capacity=2,
    )
    shadow_id = await create_schedule(
        factory,
        tenant_id,
        course_id=course_id,
        teacher_id=ids["teacher_id"],
        start_at=future_start(4),
        capacity=2,
    )

    try:
        async with session_for(factory, tenant_id) as db:
            real_result = await ScheduleRepository().increment_booked_count(db, real_id)
            await db.commit()

        async with session_for(factory, tenant_id) as db:
            shadow_result = await shadow_increment_booked_count(db, shadow_id)
            await db.commit()

        assert real_result is True
        assert shadow_result is True

        real_schedule = await fetch_schedule(factory, tenant_id, real_id)
        shadow_schedule = await fetch_schedule(factory, tenant_id, shadow_id)
        assert real_schedule.booked_count == 1
        assert shadow_schedule.booked_count == 1
    finally:
        await cleanup(
            factory,
            tenant_id,
            schedule_ids=[real_id, shadow_id],
            course_ids=[course_id],
        )


@pytest.mark.asyncio
async def test_shadow_returns_false_when_full(env):
    """满员：返回 False，booked_count 不得被改成 capacity+1。"""
    factory, ids = env
    tenant_id = ids["tenant_id"]
    course_id = await create_course(factory, tenant_id)
    schedule_id = await create_schedule(
        factory,
        tenant_id,
        course_id=course_id,
        teacher_id=ids["teacher_id"],
        start_at=future_start(3),
        capacity=1,
    )

    try:
        await _force_schedule_state(factory, tenant_id, schedule_id, booked_count=1)

        async with session_for(factory, tenant_id) as db:
            result = await shadow_increment_booked_count(db, schedule_id)
            await db.commit()

        assert result is False
        schedule = await fetch_schedule(factory, tenant_id, schedule_id)
        assert schedule.booked_count == 1
    finally:
        await cleanup(
            factory, tenant_id, schedule_ids=[schedule_id], course_ids=[course_id]
        )


@pytest.mark.asyncio
async def test_shadow_returns_false_when_schedule_cancelled(env):
    """非 NORMAL 状态：即使名额没满也必须返回 False。"""
    factory, ids = env
    tenant_id = ids["tenant_id"]
    course_id = await create_course(factory, tenant_id)
    schedule_id = await create_schedule(
        factory,
        tenant_id,
        course_id=course_id,
        teacher_id=ids["teacher_id"],
        start_at=future_start(3),
        capacity=10,
    )

    try:
        await _force_schedule_state(
            factory, tenant_id, schedule_id, status=ScheduleStatus.CANCELLED.value
        )

        async with session_for(factory, tenant_id) as db:
            result = await shadow_increment_booked_count(db, schedule_id)
            await db.commit()

        assert result is False
        schedule = await fetch_schedule(factory, tenant_id, schedule_id)
        assert schedule.booked_count == 0
    finally:
        await cleanup(
            factory, tenant_id, schedule_ids=[schedule_id], course_ids=[course_id]
        )


@pytest.mark.asyncio
async def test_shadow_concurrent_last_seat_only_one_wins(env):
    """并发：capacity=1，两个事务同时抢，只能有一个 True，且最终 booked_count=1。

    关键设计：用同步屏障强制两个 worker 都在 SELECT 之后、COMMIT 之前停住。
    这样两个事务真正交错，而不是靠时序运气——没有锁的实现会在这里暴露。
    """
    factory, ids = env
    tenant_id = ids["tenant_id"]
    course_id = await create_course(factory, tenant_id)
    schedule_id = await create_schedule(
        factory,
        tenant_id,
        course_id=course_id,
        teacher_id=ids["teacher_id"],
        start_at=future_start(3),
        capacity=1,
    )

    # 同步屏障：两个 worker 都完成 SELECT 后才允许 COMMIT
    both_selected = asyncio.Event()
    select_count = 0

    async def worker_with_barrier() -> bool:
        nonlocal select_count
        async with session_for(factory, tenant_id) as db:
            result = await shadow_increment_booked_count(db, schedule_id)
            select_count += 1
            if select_count == 2:
                both_selected.set()
            # 等另一个 worker 也完成 SELECT，强制事务交错
            await asyncio.wait_for(both_selected.wait(), timeout=5)
            await db.commit()
            return result

    try:
        results = await asyncio.gather(
            worker_with_barrier(),
            worker_with_barrier(),
        )
        assert sorted(results) == [False, True], (
            f"两个事务都返回了成功——没有行锁导致超卖: {results}"
        )

        schedule = await fetch_schedule(factory, tenant_id, schedule_id)
        assert schedule.booked_count == 1
    finally:
        await cleanup(
            factory, tenant_id, schedule_ids=[schedule_id], course_ids=[course_id]
        )
