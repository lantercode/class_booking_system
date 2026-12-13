"""R09-1：影子重建 claim_for_update_skip_locked + mark_done/mark_failed/mark_dead。

目标：闭卷重写认领 SQL 与终态函数，对照真实实现验证理解。

验收：
1. 租约过期可接管
2. attempts 达上限转 dead
3. 终态不可回退（done/failed/dead 不能再被 claim）

真实实现：modules/task/repository.py:148-252, modules/task/worker.py:187-235
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.tenant_context import set_tenant_id
from app.modules.task.models import JobQueue, JobStatus


# ---------------------------------------------------------------------------
# 影子实现（闭卷写，自己想出来的）
# ---------------------------------------------------------------------------

_SHADOW_CLAIM_SQL = text(
    """
    WITH claimed AS (
        SELECT id
        FROM job_queue
        WHERE
            -- 条件 1: pending 且 run_at 已到
            (status = 'pending' AND run_at <= now())
            -- 条件 2: failed 可重试
         OR (status = 'failed')
            -- 条件 3: running 但租约过期
         OR (status = 'running' AND locked_at + make_interval(secs => :lease) <= now())
        ORDER BY run_at ASC, id ASC
        LIMIT :batch
        FOR UPDATE SKIP LOCKED
    )
    UPDATE job_queue
    SET
        status = 'running',
        locked_by = :worker_id,
        locked_at = now()
    FROM claimed
    WHERE job_queue.id = claimed.id
    RETURNING
        job_queue.id,
        job_queue.tenant_id,
        job_queue.type,
        job_queue.payload,
        job_queue.status,
        job_queue.attempts,
        job_queue.locked_by
    """
)


async def shadow_claim(db, *, worker_id: str, lease_seconds: int, batch_size: int) -> list[dict]:
    result = await db.execute(
        _SHADOW_CLAIM_SQL.bindparams(lease=lease_seconds, batch=batch_size, worker_id=worker_id)
    )
    return [dict(row) for row in result.mappings().all()]


async def shadow_mark_done(db, job_id: int) -> None:
    """成功回写：校验终态不可回退。"""
    from app.modules.task.models import JobQueue, JobStatus
    from sqlalchemy import select, update

    row = (await db.execute(select(JobQueue).where(JobQueue.id == job_id))).scalar_one_or_none()
    if row is None:
        raise ValueError(f"job {job_id} not found")
    if row.status in {JobStatus.DONE, JobStatus.DEAD}:
        raise ValueError(f"terminal state {row.status} cannot be marked done")

    await db.execute(
        update(JobQueue)
        .where(JobQueue.id == job_id)
        .values(status=JobStatus.DONE, locked_by=None, locked_at=None)
    )
    await db.flush()


async def shadow_mark_failed(db, job_id: int, error_text: str, *, max_attempts: int) -> None:
    """失败回写：attempts+1，达上限转 dead。"""
    from app.modules.task.models import JobQueue, JobStatus
    from sqlalchemy import select, update, func

    row = (await db.execute(select(JobQueue).where(JobQueue.id == job_id))).scalar_one_or_none()
    if row is None:
        raise ValueError(f"job {job_id} not found")
    if row.status in {JobStatus.DONE, JobStatus.DEAD}:
        raise ValueError(f"terminal state {row.status} cannot be marked failed")

    next_attempts = (row.attempts or 0) + 1
    new_status = JobStatus.DEAD if next_attempts >= max_attempts else JobStatus.FAILED

    await db.execute(
        update(JobQueue)
        .where(JobQueue.id == job_id)
        .values(
            status=new_status,
            attempts=next_attempts,
            last_error=error_text[:1000],
            locked_by=None,
            locked_at=None,
        )
    )
    await db.flush()


async def shadow_mark_dead(db, job_id: int, error_text: str) -> None:
    """标记死信：终态。"""
    from app.modules.task.models import JobQueue, JobStatus
    from sqlalchemy import select, update

    row = (await db.execute(select(JobQueue).where(JobQueue.id == job_id))).scalar_one_or_none()
    if row is None:
        raise ValueError(f"job {job_id} not found")
    if row.status in {JobStatus.DONE, JobStatus.DEAD}:
        raise ValueError(f"terminal state {row.status}")

    await db.execute(
        update(JobQueue)
        .where(JobQueue.id == job_id)
        .values(status=JobStatus.DEAD, last_error=error_text[:1000])
    )
    await db.flush()


# ---------------------------------------------------------------------------
# 测试（不需要改）
# ---------------------------------------------------------------------------


@pytest.fixture(scope="function")
async def sf():
    from app.core.config import get_settings

    settings = get_settings()
    engine = create_async_engine(settings.DATABASE_URL, echo=False, pool_size=4, max_overflow=4)
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    yield session_factory
    await engine.dispose()


@pytest.fixture(autouse=True)
async def _clean(sf):
    async with sf() as db:
        await db.execute(text("DELETE FROM job_queue"))
        await db.commit()
    yield


def _make_job(tenant_id: int = 1, *, status: str = "pending") -> JobQueue:
    return JobQueue(
        tenant_id=tenant_id,
        type="test_task",
        idempotency_key=f"r09-{datetime.now(timezone.utc).timestamp()}",
        payload={"x": 1},
        run_at=datetime.now(timezone.utc),
        status=status,
    )


async def test_claim_pending_and_lease_expired(sf):
    """pending 可认领；running 租约未过期不可；租约过期可接管。"""
    set_tenant_id(1)

    # 插入 pending 任务
    async with sf() as db:
        job = _make_job()
        db.add(job)
        await db.commit()
        job_id = job.id

    # A 认领
    async with sf() as db:
        set_tenant_id(1)
        jobs = await shadow_claim(db, worker_id="A", lease_seconds=2, batch_size=10)
        await db.commit()
        assert len(jobs) == 1
        assert jobs[0]["locked_by"] == "A"

    # B 立刻来认领（租约未过期）→ 拿不到
    async with sf() as db:
        set_tenant_id(1)
        jobs = await shadow_claim(db, worker_id="B", lease_seconds=2, batch_size=10)
        await db.commit()
        assert len(jobs) == 0

    # 等租约过期
    await asyncio.sleep(2.5)

    # B 接管
    async with sf() as db:
        set_tenant_id(1)
        jobs = await shadow_claim(db, worker_id="B", lease_seconds=2, batch_size=10)
        await db.commit()
        assert len(jobs) == 1
        assert jobs[0]["locked_by"] == "B"


async def test_terminal_states_not_claimable(sf):
    """done/dead 不可被 claim。"""
    set_tenant_id(1)

    async with sf() as db:
        job_done = _make_job(status=JobStatus.DONE)
        job_dead = _make_job(status=JobStatus.DEAD)
        db.add_all([job_done, job_dead])
        await db.commit()

    async with sf() as db:
        set_tenant_id(1)
        jobs = await shadow_claim(db, worker_id="A", lease_seconds=30, batch_size=10)
        await db.commit()
        assert len(jobs) == 0


async def test_mark_done_then_cannot_fail(sf):
    """mark_done 后再 mark_failed 应被拒绝。"""
    set_tenant_id(1)

    async with sf() as db:
        job = _make_job()
        db.add(job)
        await db.commit()
        job_id = job.id

    async with sf() as db:
        set_tenant_id(1)
        await shadow_mark_done(db, job_id)
        await db.commit()

    # 尝试标记 failed → 应拒绝
    async with sf() as db:
        set_tenant_id(1)
        with pytest.raises(ValueError):  # 终态 DEAD 不可再迁移
            await shadow_mark_failed(db, job_id, "too late", max_attempts=5)
            await db.flush()


async def test_mark_failed_attempts_limit_to_dead(sf):
    """attempts 达上限后转 dead，不再被 claim。"""
    set_tenant_id(1)

    async with sf() as db:
        job = _make_job()
        db.add(job)
        await db.commit()
        job_id = job.id

    # 连续失败直到上限
    for i in range(3):
        async with sf() as db:
            set_tenant_id(1)
            await shadow_mark_failed(db, job_id, f"attempt {i}", max_attempts=3)
            await db.commit()

    # 验证已转 dead
    async with sf() as db:
        set_tenant_id(1)
        job = await db.get(JobQueue, job_id)
        assert job.status == JobStatus.DEAD
        assert job.attempts == 3

    # dead 不可被 claim
    async with sf() as db:
        set_tenant_id(1)
        jobs = await shadow_claim(db, worker_id="A", lease_seconds=30, batch_size=10)
        await db.commit()
        assert len(jobs) == 0
