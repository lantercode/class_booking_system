"""练习 3 单测：Tool 执行记录。

验收：重复调用同一 key 只产生一条成功记录并返回原结果。
"""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.ai.reliability.tool_execution import (
    ToolExecutionRecord,
    ToolExecutionStatus,
    find_replay,
    finish_execution,
    start_execution,
)


@pytest.fixture(scope="function")
async def sf():
    from app.core.config import get_settings

    settings = get_settings()
    engine = create_async_engine(settings.DATABASE_URL, echo=False, pool_size=4, max_overflow=4)
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    yield session_factory
    await engine.dispose()


@pytest.fixture(autouse=True)
async def _setup_table(sf):
    """创建原型表（项目没有这张表，测试时建表，结束后 drop）。"""
    async with sf() as db:
        await db.run_sync(lambda s: ToolExecutionRecord.__table__.create(bind=s.bind))
        await db.commit()
    yield
    async with sf() as db:
        await db.run_sync(lambda s: ToolExecutionRecord.__table__.drop(bind=s.bind))
        await db.commit()


async def test_start_returns_new_id(sf):
    async with sf() as db:
        eid = await start_execution(
            db, task_key="t1", tool_name="tool_a", idempotency_key="key-1"
        )
        assert isinstance(eid, int)
        await db.commit()


async def test_same_key_replay_returns_original_result(sf):
    """核心验收：同一 key 调两次，第二次直接重放第一次的结果。"""
    async with sf() as db:
        eid = await start_execution(db, task_key="t1", tool_name="tool_a", idempotency_key="key-x")
        await db.commit()

    async with sf() as db:
        await finish_execution(
            db,
            execution_id=eid,
            status=ToolExecutionStatus.SUCCEEDED,
            result={"booking_id": 123, "seat": 1},
            error=None,
        )
        await db.commit()

    # 第二次同 key 进来
    async with sf() as db:
        replay = await find_replay(db, idempotency_key="key-x")
        assert replay is not None
        assert replay["result"]["booking_id"] == 123


async def test_succeeded_cannot_be_overwritten_by_failed(sf):
    """SUCCEEDED 之后不能回退到 FAILED。"""
    async with sf() as db:
        eid = await start_execution(db, task_key="t1", tool_name="tool_a", idempotency_key="key-y")
        await db.commit()

    async with sf() as db:
        await finish_execution(
            db, execution_id=eid, status=ToolExecutionStatus.SUCCEEDED,
            result={"ok": True}, error=None,
        )
        await db.commit()

    async with sf() as db:
        with pytest.raises(ValueError):  # 终态 SUCCEEDED 不可回退到 FAILED
            await finish_execution(
                db, execution_id=eid, status=ToolExecutionStatus.FAILED,
                result=None, error="boom",
            )
