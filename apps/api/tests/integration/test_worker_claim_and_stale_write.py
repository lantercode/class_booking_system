"""练习 6：双 Worker 认领与旧 Worker 写入（集成测试）。

目标：验证任务队列的互斥认领与租约接管。

两个实验：
1. 两个 Worker 并发 claim 同一条 pending 任务，只有一方拿到。
2. 模拟租约过期后 B 接管，A 用旧身份 mark_done 是否被允许。

对照代码：modules/task/repository.py:183-205 (claim), modules/task/worker.py:187-235
"""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from app.core.tenant_context import set_tenant_id
from app.modules.task.models import JobQueue, JobStatus
from app.modules.task.repository import JobQueueRepository as TaskRepository


@pytest.fixture(scope="function")
async def sf():
    from app.core.config import get_settings
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    settings = get_settings()
    engine = create_async_engine(settings.DATABASE_URL, echo=False, pool_size=4, max_overflow=4)
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    yield session_factory
    await engine.dispose()


@pytest.fixture(autouse=True)
async def _clean_job_queue(sf):
    """测试前清空 job_queue，避免历史 pending 任务污染认领结果。"""
    async with sf() as db:
        await db.execute(text("DELETE FROM job_queue"))
        await db.commit()
    yield


def _make_job(tenant_id: int, *, run_at: datetime | None = None) -> JobQueue:
    return JobQueue(
        tenant_id=tenant_id,
        type="notify_student",
        idempotency_key=f"idem-{datetime.now().timestamp()}",
        payload={"booking_id": 1},
        run_at=run_at or datetime.now(timezone.utc),
        status=JobStatus.PENDING,
    )


async def test_two_workers_claim_same_job_only_once(sf):
    """入队 1 条 pending，两 Worker 并发 claim，只有一方拿到。"""
    tenant_id = 1
    set_tenant_id(tenant_id)

    async with sf() as db:
        db.add(_make_job(tenant_id))
        await db.commit()

    async def claim(worker_id: str):
        async with sf() as db:
            set_tenant_id(tenant_id)
            repo = TaskRepository()
            jobs = await repo.claim_for_update_skip_locked(
                db, worker_id=worker_id, lease_seconds=30, batch_size=10,
            )
            await db.commit()
            return jobs

    results = await asyncio.gather(claim("worker-A"), claim("worker-B"))
    claimed_a, claimed_b = results

    total = len(claimed_a) + len(claimed_b)
    assert total == 1, f"预期总共 1 条被认领，实际 A={len(claimed_a)} B={len(claimed_b)}"

    # 验证 locked_by 只属于一方
    async with sf() as db:
        set_tenant_id(tenant_id)
        job = await db.get(JobQueue, (claimed_a + claimed_b)[0]["id"])
        assert job.locked_by in ("worker-A", "worker-B")


async def test_stale_worker_cannot_overwrite_after_lease_expiry(sf):
    """租约过期后 B 接管，A 用旧身份 mark_done 应被 Fencing Token 挡住。

    修复前：A 能覆盖 B 的结果（stale write 风险）。
    修复后：mark_done WHERE 加 AND locked_by = :worker_id → A 用 locked_by='A'
           匹配行里已变成 'B' → 影响 0 行 → 静默跳过。
    """
    tenant_id = 1
    set_tenant_id(tenant_id)

    async with sf() as db:
        db.add(_make_job(tenant_id))
        await db.commit()

    # A 认领
    async with sf() as db:
        set_tenant_id(tenant_id)
        repo = TaskRepository()
        jobs = await repo.claim_for_update_skip_locked(db, worker_id="worker-A", lease_seconds=1, batch_size=10)
        await db.commit()
        assert len(jobs) == 1
        job_id = jobs[0]["id"]

    # 等待租约过期
    await asyncio.sleep(1.5)

    # B 接管
    async with sf() as db:
        set_tenant_id(tenant_id)
        repo = TaskRepository()
        jobs = await repo.claim_for_update_skip_locked(db, worker_id="worker-B", lease_seconds=1, batch_size=10)
        await db.commit()
        assert len(jobs) == 1

    # A 用旧身份 mark_done（传 worker_id='worker-A'，与当前 locked_by='worker-B' 不匹配）
    async with sf() as db:
        set_tenant_id(tenant_id)
        repo = TaskRepository()
        affected = await repo.mark_done(db, job_id, worker_id="worker-A")
        await db.commit()
        # Fencing Token 生效：影响 0 行，不覆盖
        assert affected == 0, f"预期 Fencing Token 挡住，影响 0 行；实际影响 {affected} 行"

    # 验证 B 的所有权还在
    async with sf() as db:
        set_tenant_id(tenant_id)
        job = await db.get(JobQueue, job_id)
        assert job.status == JobStatus.RUNNING  # JobStatus 是字符串常量类，不是 Enum
        assert job.locked_by == "worker-B"
