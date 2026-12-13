"""练习 7：最小 Outbox + Consumer。

目标：业务与事件同事务写入，消费端保证 at-least-once + 幂等。

你需要补全：
- enqueue_event: 与业务同事务写 outbox
- claim_events: SKIP LOCKED 认领待投递事件
- dispatch_once: 投递并更新状态
- consume_once: 先查 processed_events，同事务写业务更新 + processed_events

表在测试库用 SQL 创建，不改 alembic 正式迁移。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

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
    update,
)
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class OutboxEvent(Base):
    __tablename__ = "ai_outbox_event"

    id = Column(Integer, primary_key=True, autoincrement=True)
    event_id = Column(String(128), nullable=False)
    event_type = Column(String(64), nullable=False)
    payload_json = Column(Text, nullable=False)
    status = Column(String(16), nullable=False, default="pending")
    attempts = Column(Integer, nullable=False, default=0)
    locked_by = Column(String(32), nullable=True)
    locked_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=text("now()"))


class ProcessedEvent(Base):
    __tablename__ = "ai_processed_event"

    id = Column(Integer, primary_key=True, autoincrement=True)
    event_id = Column(String(128), nullable=False, unique=True)
    processed_at = Column(DateTime, nullable=False, server_default=text("now()"))


async def enqueue_event(
    db,
    *,
    event_id: str,
    event_type: str,
    payload: dict,
) -> None:
    """与业务同事务写 outbox。

    INSERT OutboxEvent(status='pending')。
    不自己 commit，由调用方控制事务（业务 + outbox 一起提交）。
    """
    event = OutboxEvent(
        event_id=event_id,
        event_type=event_type,
        payload_json=json.dumps(payload),
        status="pending",
        attempts=0,
    )
    db.add(event)
    await db.flush()


async def claim_events(
    db,
    *,
    worker_id: str,
    batch: int = 10,
    lease_seconds: int = 30,
) -> list[dict]:
    """SKIP LOCKED 认领待投递事件。

    CTE 选 pending → FOR UPDATE SKIP LOCKED → UPDATE 标记 locked_by/locked_at。
    返回事件列表。
    """
    sql = text(
        """
        WITH claimed AS (
            SELECT id
            FROM ai_outbox_event
            WHERE status = 'pending'
            ORDER BY id ASC
            LIMIT :batch
            FOR UPDATE SKIP LOCKED
        )
        UPDATE ai_outbox_event
        SET locked_by = :worker_id,
            locked_at = now()
        FROM claimed
        WHERE ai_outbox_event.id = claimed.id
        RETURNING
            ai_outbox_event.id,
            ai_outbox_event.event_id,
            ai_outbox_event.event_type,
            ai_outbox_event.payload_json,
            ai_outbox_event.status,
            ai_outbox_event.attempts
        """
    )
    result = await db.execute(sql.bindparams(batch=batch, worker_id=worker_id))
    return [dict(row) for row in result.mappings().all()]


async def dispatch_once(db, event: dict) -> int:
    """投递并更新状态。

    调用下游（这里用 print 模拟）。
    成功 -> UPDATE status='dispatched'。
    失败 -> attempts += 1，保持 pending。
    返回 attempts。
    """
    event_id = event["event_id"]
    try:
        # 模拟下游投递（生产环境替换为 MQ / HTTP 调用）
        print(f"[outbox] dispatching event {event_id}")
        await db.execute(
            update(OutboxEvent)
            .where(OutboxEvent.event_id == event_id)
            .values(status="dispatched")
        )
        await db.flush()
        return 0
    except Exception:
        # 失败：attempts + 1，保持 pending 等待重试
        result = await db.execute(
            update(OutboxEvent)
            .where(OutboxEvent.event_id == event_id)
            .values(attempts=OutboxEvent.attempts + 1)
            .returning(OutboxEvent.attempts)
        )
        await db.flush()
        return result.scalar_one() if result else 1


async def consume_once(db, event: dict, business_update=None) -> None:
    """消费端：先查 processed_events，同事务写业务更新 + processed_events。

    1. SELECT ProcessedEvent WHERE event_id = event['event_id']。
    2. 若已存在 -> 直接返回（幂等，不重复执行副作用）。
    3. 若不存在 -> 执行业务更新（business_update 回调，可空）。
    4. INSERT ProcessedEvent(event_id=...)。
    5. 所有写在同一事务，失败整体回滚。
    """
    event_id = event["event_id"]

    existing = (
        await db.execute(
            select(ProcessedEvent).where(ProcessedEvent.event_id == event_id)
        )
    ).scalar_one_or_none()
    if existing is not None:
        return  # 已处理过，幂等跳过

    # 执行业务副作用（由调用方注入，如更新 Redis 缓存、发通知）
    if business_update is not None:
        await business_update()

    # 记录已处理（与业务更新同事务）
    db.add(ProcessedEvent(event_id=event_id))
    await db.flush()
