"""练习 4：Agent Task 状态机。

目标：定义任务状态迁移合法性，以及恢复时的决策函数。

你需要补全：
- ALLOWED: 迁移表
- can_transition(src, dst) -> bool
- next_action(task, lease_expired, idempotency_record) -> str
"""

from __future__ import annotations

from typing import Any

# 任务状态（与 modules/task/models.py JobStatus 保持一致）
PENDING = "pending"
RUNNING = "running"
DONE = "done"
FAILED = "failed"
DEAD = "dead"

# 额外的恢复态（原型用，生产 JobQueue 没有这两列，可加在 payload 里）
RETRY_WAIT = "retry_wait"
RECOVERING = "recovering"


ALLOWED: dict[str, set[str]] = {
    # TODO(你): 填全合法迁移。例如 PENDING -> {RUNNING, DEAD}，RUNNING -> {DONE, FAILED}...
    # 约束：
    # - DONE / DEAD 是终态，不能再迁移
    # - RUNNING 不能从 DONE 来
    PENDING: {RUNNING, DEAD},
    RUNNING: {DONE, FAILED},
    FAILED: {RUNNING, DEAD},
    # 终态
    DONE: set(),
    DEAD: set(),
}


def can_transition(src: str, dst: str) -> bool:
    """判断 src -> dst 是否合法。

    查 ALLOWED 表。若 src 不在表里，返回 False。
    """
    if src not in ALLOWED:
        return False
    return dst in ALLOWED[src]


def next_action(
    task: dict,
    *,
    lease_expired: bool,
    idempotency_record: dict | None,
) -> str:
    """恢复决策：返回 'wait' | 'takeover' | 'replay' | 'retry' | 'manual'。

    输入：
    - task: {"status": str, "booking_id": int | None, ...}
    - lease_expired: 租约是否已过期
    - idempotency_record: 幂等记录，{"status": "success"|"failed"|"pending", "booking_id": int|None}

    决策逻辑（参考 03-task-state-machine.md）：
    1. 若 status == DONE -> 'replay'（直接重放结果）
    2. 若 status == RUNNING 且 lease_expired 为 False -> 'wait'（还在跑）
    3. 若 status == RUNNING 且 lease_expired 为 True：
       - 有幂等 SUCCESS 且 booking_id 非空 -> 'replay'
       - 幂等不存在 且 可确认未执行 -> 'retry'
       - 结果不明 -> 'manual'
    4. 若 status == FAILED -> 'retry'（重试）
    5. 其他 -> 'manual'

    实现上述分支。
    """
    status = task.get("status")

    # 1. 已完成 → 直接重放
    if status == DONE:
        return "replay"

    # 2. 正在跑且租约未过期 → 等待
    if status == RUNNING and not lease_expired:
        return "wait"

    # 3. 正在跑但租约已过期 → 需要判断幂等记录
    if status == RUNNING and lease_expired:
        # 有幂等 SUCCESS 且 booking_id 非空 → 重放结果
        if (
            idempotency_record is not None
            and idempotency_record.get("status") == "success"
            and idempotency_record.get("booking_id")
        ):
            return "replay"
        # 幂等不存在 → 假设未执行，重试
        # ⚠️ 简化：查不到幂等记录 ≠ 确认没执行，生产应结合"写入幂等键"与"业务落库"双证据
        if idempotency_record is None:
            return "retry"
        # 结果不明（pending / failed 等）→ 转人工
        return "manual"

    # 4. 失败 → 重试
    if status == FAILED:
        return "retry"

    # 5. 其他未知状态 → 转人工
    return "manual"
