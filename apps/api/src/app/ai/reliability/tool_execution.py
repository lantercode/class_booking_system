"""练习 3：Tool 执行记录原型。

目标：让「一次工具调用」可追溯、可判断重复执行。
生产未实现，纯原型，不接路由。

你需要补全 3 个函数：
- start_execution: 创建执行记录，返回 execution_id
- finish_execution: 写回终态
- find_replay: 已成功则返回可重放结果

关键约束：
- idempotency_key 必须唯一（唯一索引在哪几列？）
- 状态迁移只允许：PENDING -> RUNNING -> (SUCCEEDED|FAILED|TIMEOUT|UNKNOWN)
- 不允许在 SUCCEEDED 之后被覆盖为 FAILED
"""

from __future__ import annotations

import json
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    Column,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    select,
    text,
)
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


class ToolExecutionStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMEOUT = "timeout"
    UNKNOWN = "unknown"


class ToolExecutionRecord(Base):
    __tablename__ = "ai_tool_execution_record"

    id = Column(Integer, primary_key=True, autoincrement=True)
    task_key = Column(String(128), nullable=False)
    tool_name = Column(String(64), nullable=False)
    idempotency_key = Column(String(128), nullable=False)
    status = Column(String(16), nullable=False, default=ToolExecutionStatus.PENDING.value)
    result_json = Column(Text, nullable=True)
    error = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=text("now()"))
    updated_at = Column(DateTime, nullable=False, server_default=text("now()"))

    __table_args__ = (
        # TODO(你): 唯一索引应该加在哪几列？
        # 提示：同一 idempotency_key 在同一 task_key 下只能有一条成功记录。
        UniqueConstraint("task_key", "idempotency_key", name="uq_tool_exec_task_key"),
        Index("idx_tool_exec_key", "idempotency_key"),
    )


async def start_execution(
    db,
    *,
    task_key: str,
    tool_name: str,
    idempotency_key: str,
) -> int:
    """创建一次执行记录，返回 execution_id。

    TODO(你):
    1. 先查是否已存在 (task_key, idempotency_key) 的记录。
    2. 若存在且状态为 SUCCEEDED，直接返回其 id（重放入口）。
    3. 若存在且状态为 RUNNING，可选择等待或直接返回其 id（这里简单返回 id）。
    4. 不存在则创建新记录，状态 PENDING，返回 id。
    """
    stmt = select(ToolExecutionRecord).where(
        ToolExecutionRecord.task_key == task_key,
        ToolExecutionRecord.idempotency_key == idempotency_key,
    )
    existing = (await db.execute(stmt)).scalar_one_or_none()
    if existing is not None:
        return existing.id

    record = ToolExecutionRecord(
        task_key=task_key,
        tool_name=tool_name,
        idempotency_key=idempotency_key,
        status=ToolExecutionStatus.PENDING.value,
    )
    db.add(record)
    await db.flush()
    return record.id  # type: ignore[return-value]


async def finish_execution(
    db,
    *,
    execution_id: int,
    status: ToolExecutionStatus,
    result: dict | None,
    error: str | None,
) -> None:
    """写回终态。

    TODO(你):
    1. 查 execution_id 对应记录。
    2. 校验当前状态是否允许迁移到目标 status（不能从 SUCCEEDED 回退）。
    3. 若 status == SUCCEEDED，写入 result_json。
    4. 若 status in (FAILED, TIMEOUT, UNKNOWN)，写入 error。
    5. 更新 updated_at，commit。
    """
    record = (
        await db.execute(
            select(ToolExecutionRecord).where(ToolExecutionRecord.id == execution_id)
        )
    ).scalar_one_or_none()
    if record is None:
        raise ValueError(f"execution_id {execution_id} not found")

    current = record.status
    target = status.value

    # 终态不可回退
    TERMINAL = {
        ToolExecutionStatus.SUCCEEDED.value,
        ToolExecutionStatus.FAILED.value,
        ToolExecutionStatus.TIMEOUT.value,
        ToolExecutionStatus.UNKNOWN.value,
    }
    if current in TERMINAL:
        raise ValueError(f"cannot transition from terminal state {current} to {target}")

    # 合法迁移表
    ALLOWED: dict[str, set[str]] = {
        ToolExecutionStatus.PENDING.value: {
            ToolExecutionStatus.RUNNING.value,
            ToolExecutionStatus.SUCCEEDED.value,
            ToolExecutionStatus.FAILED.value,
            ToolExecutionStatus.TIMEOUT.value,
            ToolExecutionStatus.UNKNOWN.value,
        },
        ToolExecutionStatus.RUNNING.value: {
            ToolExecutionStatus.SUCCEEDED.value,
            ToolExecutionStatus.FAILED.value,
            ToolExecutionStatus.TIMEOUT.value,
            ToolExecutionStatus.UNKNOWN.value,
        },
    }
    if target not in ALLOWED.get(current, set()):
        raise ValueError(f"illegal transition {current} -> {target}")

    record.status = target
    if status == ToolExecutionStatus.SUCCEEDED:
        record.result_json = json.dumps(result) if result is not None else None
    else:
        record.error = error
    record.updated_at = datetime.utcnow()
    await db.flush()


async def find_replay(
    db,
    *,
    idempotency_key: str,
) -> dict | None:
    """已成功则返回可重放结果。

    TODO(你):
    1. 按 idempotency_key 查最新一条记录。
    2. 若状态为 SUCCEEDED，返回 {"execution_id": id, "result": result_dict}。
    3. 否则返回 None。
    """
    record = (
        await db.execute(
            select(ToolExecutionRecord)
            .where(ToolExecutionRecord.idempotency_key == idempotency_key)
            .order_by(ToolExecutionRecord.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if record is None:
        return None
    if record.status != ToolExecutionStatus.SUCCEEDED.value:
        return None
    result_data = json.loads(record.result_json) if record.result_json else None
    return {"execution_id": record.id, "result": result_data}
