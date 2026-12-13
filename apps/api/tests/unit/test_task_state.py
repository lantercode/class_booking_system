"""练习 4 单测：Agent Task 状态机。

必测用例：
1. SUCCEEDED 不能再转 RUNNING
2. RUNNING + 租约未过期 -> wait
3. 租约过期 + 幂等 SUCCESS + booking_id -> replay
4. 租约过期 + 幂等不存在 + 可确认未执行 -> retry
5. 租约过期 + 结果不明 -> manual
"""

import pytest

from app.ai.reliability.task_state import (
    DONE,
    FAILED,
    RUNNING,
    can_transition,
    next_action,
)


async def test_done_is_terminal():
    assert can_transition(DONE, RUNNING) is False


async def test_running_lease_not_expired_wait():
    task = {"status": RUNNING, "booking_id": None}
    action = next_action(task, lease_expired=False, idempotency_record=None)
    assert action == "wait"


async def test_running_lease_expired_replay():
    task = {"status": RUNNING, "booking_id": None}
    idem = {"status": "success", "booking_id": 456}
    action = next_action(task, lease_expired=True, idempotency_record=idem)
    assert action == "replay"


async def test_running_lease_expired_retry():
    task = {"status": RUNNING, "booking_id": None}
    action = next_action(task, lease_expired=True, idempotency_record=None)
    # 幂等不存在且可确认未执行 -> retry
    assert action == "retry"


async def test_running_lease_expired_manual():
    task = {"status": RUNNING, "booking_id": None}
    # 结果不明：幂等记录存在但状态非 success/failed
    idem = {"status": "pending", "booking_id": None}
    action = next_action(task, lease_expired=True, idempotency_record=idem)
    assert action == "manual"


async def test_failed_retry():
    task = {"status": FAILED, "booking_id": None}
    action = next_action(task, lease_expired=False, idempotency_record=None)
    assert action == "retry"


async def test_done_replay():
    task = {"status": DONE, "booking_id": 789}
    action = next_action(task, lease_expired=False, idempotency_record=None)
    assert action == "replay"
