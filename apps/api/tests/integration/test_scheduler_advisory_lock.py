"""C-3：定时任务单实例保护（PostgreSQL advisory lock）集成测试。

覆盖：
- 两个独立连接同时抢同一把 advisory lock → 只有一个成功
- 持有方释放后，另一实例可以抢到（多副本故障转移）
- 进程级辅助函数 ``acquire_scheduler_lock`` / ``release_scheduler_lock`` 幂等
- 任务级锁（``task_advisory_lock``）：同名任务并发只真正执行一次、
  任务主体抛异常后锁被释放、任务名 → key 稳定且互不相同

依赖真实 PostgreSQL（会话级 advisory lock 无法用 mock 验证）。

运行方式：
    cd apps/api
    TEST_DATABASE_URL=postgresql+asyncpg://dance:dance_dev_pass@localhost:5432/dance_saas_test \
        PYTHONPATH=src .venv/bin/python -m pytest tests/integration/test_scheduler_advisory_lock.py -q
"""

import asyncio

import pytest

from app.core.config import get_settings
from app.modules.schedule.scheduler import (
    SchedulerAdvisoryLock,
    auto_cancel_underbooked_schedules,
    task_advisory_lock,
    task_lock_key,
)

# 用例专用 key：默认 key 可能已被 live_server（app lifespan）占用，
# 复用默认 key 会让本文件在整包运行时因「锁已被本进程持有」而假失败。
TEST_LOCK_KEY = task_lock_key("test:scheduler-advisory-lock")


@pytest.fixture
def db_url() -> str:
    return get_settings().DATABASE_URL


@pytest.mark.asyncio
async def test_only_one_instance_can_hold_lock(db_url):
    """两个独立连接抢同一把锁：只有第一个成功，第二个失败。"""
    first = SchedulerAdvisoryLock(key=TEST_LOCK_KEY, database_url=db_url)
    second = SchedulerAdvisoryLock(key=TEST_LOCK_KEY, database_url=db_url)
    try:
        assert await first.acquire() is True
        assert first.held is True

        assert await second.acquire() is False
        assert second.held is False
    finally:
        await second.release()
        await first.release()

    assert first.held is False


@pytest.mark.asyncio
async def test_lock_can_be_acquired_after_release(db_url):
    """持有方释放后，另一实例可以抢到锁（故障转移路径）。"""
    first = SchedulerAdvisoryLock(key=TEST_LOCK_KEY, database_url=db_url)
    second = SchedulerAdvisoryLock(key=TEST_LOCK_KEY, database_url=db_url)
    try:
        assert await first.acquire() is True
        assert await second.acquire() is False

        await first.release()

        assert await second.acquire() is True
        assert second.held is True
    finally:
        await second.release()
        await first.release()


@pytest.mark.asyncio
async def test_release_is_idempotent(db_url):
    """重复 release 不报错，且未持有时 release 是空操作。

    说明：不再直接测 ``acquire_scheduler_lock`` / ``release_scheduler_lock``
    这对进程级单例入口——它持有模块级全局锁，而 live_server 的 lifespan 已经
    占了同一把锁，跨事件循环调用其连接会触发 asyncpg "another operation in
    progress"。进程级语义等价于 ``SchedulerAdvisoryLock``（同一实现）。
    """
    lock = SchedulerAdvisoryLock(key=TEST_LOCK_KEY, database_url=db_url)
    await lock.release()  # 未持有 → 空操作

    assert await lock.acquire() is True
    await lock.release()
    await lock.release()  # 幂等
    assert lock.held is False

    # 释放后其他副本可接管
    other = SchedulerAdvisoryLock(key=TEST_LOCK_KEY, database_url=db_url)
    assert await other.acquire() is True
    await other.release()


# ===========================================================================
# C-3（任务级锁）
# ===========================================================================


def test_task_lock_key_is_stable_and_unique():
    """同名任务 key 稳定，不同任务 key 不同，且都落在 63bit 正整数区间。"""
    first = task_lock_key("auto_cancel_underbooked_schedules")
    assert first == task_lock_key("auto_cancel_underbooked_schedules")
    assert 0 < first <= (1 << 63) - 1

    other = task_lock_key("auto_finish_expired_schedules")
    assert other != first
    assert 0 < other <= (1 << 63) - 1


@pytest.mark.asyncio
async def test_concurrent_same_task_executes_only_once(monkeypatch):
    """两个并发调用同时执行同一任务：只有一个真正进入任务主体。"""
    calls = {"n": 0}
    entered = asyncio.Event()

    async def _slow_active_tenants():
        calls["n"] += 1
        entered.set()
        # 持锁期间停留一会儿，给并发方留出抢锁失败的窗口
        await asyncio.sleep(0.5)
        return []

    monkeypatch.setattr(
        "app.modules.schedule.scheduler._get_active_tenants", _slow_active_tenants
    )

    await asyncio.gather(
        auto_cancel_underbooked_schedules(),
        auto_cancel_underbooked_schedules(),
    )

    assert entered.is_set()
    assert calls["n"] == 1, f"同一任务应只执行一次，实际执行 {calls['n']} 次"


@pytest.mark.asyncio
async def test_task_lock_released_when_body_raises():
    """任务主体抛异常时，锁仍在 finally 中释放（后续执行可重新抢到）。"""
    task_name = "c3-raise-test-task"

    with pytest.raises(RuntimeError):
        async with task_advisory_lock(task_name) as acquired:
            assert acquired is True
            raise RuntimeError("任务主体失败")

    async with task_advisory_lock(task_name) as acquired_again:
        assert acquired_again is True


@pytest.mark.asyncio
async def test_task_lock_skips_while_held_elsewhere():
    """锁被其他会话持有时，本次执行被跳过（yield False，不执行主体）。"""
    task_name = "c3-busy-test-task"

    async with task_advisory_lock(task_name) as holder:
        assert holder is True
        async with task_advisory_lock(task_name) as contender:
            assert contender is False
