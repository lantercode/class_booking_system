"""R07-4 影子重建：decrement_booked_count 的锁与边界。

训练规则（见 day07.md §6.1 / 05-coding-exercises.md）：
- 只允许修改 shadow_decrement_booked_count 的函数体；
- 写之前不要打开 src/app/modules/schedule/repository.py 的 decrement 部分；
- 四个用例全部通过后，再对照真实实现记录差异。

与 increment_booked_count 的关键差异（先想清楚再写）：
1. 取消要「可靠释放名额」，被锁时应该等待而不是跳过；
2. 排期即便已取消/非 NORMAL，取消已约的名额仍需回补；
3. booked_count 不能减到负数，但守卫放在拿锁之后。

运行方式（在 apps/api 下）：
    TEST_DATABASE_URL=... PYTHONPATH=src .venv/bin/python -m pytest \\
        tests/rebuild/test_r07_4_decrement_booked_count.py -q
"""

import asyncio
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenant_context import set_tenant_id
from app.modules.schedule.models import CourseSchedule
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


async def shadow_decrement_booked_count(db: AsyncSession, schedule_id: int) -> bool:
    """TODO(你)：闭卷重写「释放名额」。

    契约（与真实实现语义一致）：
    1. 按 id 定位排期并加行锁；
    2. 被其他事务锁定时应等待（取消要可靠回补，不应快速失败）；
    3. 拿到行后若 booked_count > 0 则 -1，不做容量/状态过滤；
    4. 不 commit —— 事务边界由调用方决定；
    5. 排期不存在返回 False，其余返回 True（即使 booked_count 原本为 0）。

    提示（卡住再看）：
    - 与 increment 对比：去掉哪些 WHERE 条件？锁参数去掉什么？
    - 负数守卫放在拿到锁之后、写之前。
    """
    stmt = (
        select(CourseSchedule)
        .where(CourseSchedule.id == schedule_id)
        .with_for_update()
    )
    result = await db.execute(stmt)
    schedule = result.scalar_one_or_none()
    if not schedule:
        return False
    if schedule.booked_count > 0:
        schedule.booked_count -= 1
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
        result = await shadow_decrement_booked_count(db, schedule_id)
        await db.commit()
        return result


# ---------------------------------------------------------------------------
# 用例 1：差分 — 影子与真实实现结果一致
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_shadow_matches_real_when_count_positive(env):
    """差分：名额 > 0 时，影子实现与真实实现结果一致。"""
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
        await _force_schedule_state(factory, tenant_id, real_id, booked_count=1)
        await _force_schedule_state(factory, tenant_id, shadow_id, booked_count=1)

        async with session_for(factory, tenant_id) as db:
            real_result = await ScheduleRepository().decrement_booked_count(db, real_id)
            await db.commit()

        async with session_for(factory, tenant_id) as db:
            shadow_result = await shadow_decrement_booked_count(db, shadow_id)
            await db.commit()

        assert real_result is True
        assert shadow_result is True

        real_schedule = await fetch_schedule(factory, tenant_id, real_id)
        shadow_schedule = await fetch_schedule(factory, tenant_id, shadow_id)
        assert real_schedule.booked_count == 0
        assert shadow_schedule.booked_count == 0
    finally:
        await cleanup(
            factory,
            tenant_id,
            schedule_ids=[real_id, shadow_id],
            course_ids=[course_id],
        )


# ---------------------------------------------------------------------------
# 用例 2：booked_count=0 边界 — 不负数
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_shadow_does_not_go_negative(env):
    """名额已为 0：返回 True 但 booked_count 保持 0，不减成 -1。"""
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
        # booked_count 已经是 0
        async with session_for(factory, tenant_id) as db:
            result = await shadow_decrement_booked_count(db, schedule_id)
            await db.commit()

        assert result is True
        schedule = await fetch_schedule(factory, tenant_id, schedule_id)
        assert schedule.booked_count == 0, "booked_count 不能减成负数"
    finally:
        await cleanup(
            factory, tenant_id, schedule_ids=[schedule_id], course_ids=[course_id]
        )


# ---------------------------------------------------------------------------
# 用例 3：排期不存在 → False
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_shadow_returns_false_when_schedule_not_found(env):
    """排期不存在：返回 False，不抛异常。"""
    factory, ids = env
    tenant_id = ids["tenant_id"]

    async with session_for(factory, tenant_id) as db:
        result = await shadow_decrement_booked_count(db, schedule_id=99999999)
        await db.commit()

    assert result is False


# ---------------------------------------------------------------------------
# 用例 4：并发取消 — 阻塞锁保证两个 decrement 都成功
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_shadow_concurrent_decrement_both_succeed(env):
    """并发：booked_count=2，两个事务同时 decrement。

    与 increment 的 skip_locked 不同，decrement 用阻塞锁：两个取消都应
    成功，booked_count 最终归 0。用屏障强制两事务在 SELECT 后、COMMIT 前
    交错，验证阻塞锁 + 负数守卫的正确性。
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
        capacity=10,
    )

    # 同步屏障放在「抢锁之前」：两个 worker 都开启事务、即将 SELECT FOR UPDATE
    # 时才放行，随后靠阻塞行锁自然串行——A 持锁 decrement + commit，B 等锁
    # 释放后再 decrement + commit。
    #
    # 注意：不能像 R07-2 那样把屏障放在 decrement 之后。阻塞锁下 A 持锁等 B、
    # B 等 A 的行锁，会直接死锁。skip_locked 才允许「锁后屏障」。
    both_ready = asyncio.Event()
    ready_count = 0

    async def worker_with_barrier() -> bool:
        nonlocal ready_count
        async with session_for(factory, tenant_id) as db:
            ready_count += 1
            if ready_count == 2:
                both_ready.set()
            await asyncio.wait_for(both_ready.wait(), timeout=5)
            result = await shadow_decrement_booked_count(db, schedule_id)
            await db.commit()
            return result

    try:
        await _force_schedule_state(factory, tenant_id, schedule_id, booked_count=2)

        results = await asyncio.gather(
            worker_with_barrier(),
            worker_with_barrier(),
        )
        assert results == [True, True], (
            f"两个取消都应成功（阻塞锁）: {results}"
        )

        schedule = await fetch_schedule(factory, tenant_id, schedule_id)
        assert schedule.booked_count == 0
    finally:
        await cleanup(
            factory, tenant_id, schedule_ids=[schedule_id], course_ids=[course_id]
        )
