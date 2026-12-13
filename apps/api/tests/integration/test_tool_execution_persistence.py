"""Tool 执行记录的真实数据库落库验证。

只验证模型与 SQL 能在 PostgreSQL 上正确工作：
- create_running 写入 running；
- finish 回写终态、耗时、截断后的结果；
- 同一事务内可立即查回。
"""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.ai.harness.models import ToolExecution, ToolExecutionStatus
from app.ai.harness.repository import ToolExecutionRepository
from app.modules.tenant.models import Tenant


async def test_tool_execution_roundtrip(db_session):
    tenant = (
        await db_session.execute(select(Tenant).where(Tenant.slug == "dance-school"))
    ).scalar_one_or_none()
    if tenant is None:
        pytest.skip("测试库缺少 dance-school 种子租户")

    repo = ToolExecutionRepository()
    row = await repo.create_running(
        db_session,
        tenant_id=tenant.id,
        user_id=1,
        session_id="it-session",
        tool_name="query_courses",
        arguments={"keyword": "瑜伽"},
    )
    await db_session.flush()

    assert row.status == ToolExecutionStatus.RUNNING
    assert row.execution_id is not None

    await repo.finish(
        db_session,
        tenant_id=tenant.id,
        execution_id=row.execution_id,
        status=ToolExecutionStatus.SUCCESS,
        result_text="ok",
        result_data={"ok": True},
        error_type=None,
        latency_ms=7,
    )
    await db_session.flush()

    got = await repo.get_by_execution_id(
        db_session, tenant_id=tenant.id, execution_id=row.execution_id
    )
    assert got is not None
    assert got.status == ToolExecutionStatus.SUCCESS
    assert got.result_text == "ok"
    assert got.result_data == {"ok": True}
    assert got.latency_ms == 7
    assert got.finished_at is not None


async def _tenant_id(db_session) -> int:
    tenant = (
        await db_session.execute(select(Tenant).where(Tenant.slug == "dance-school"))
    ).scalar_one_or_none()
    if tenant is None:
        pytest.skip("测试库缺少 dance-school 种子租户")
    return tenant.id


async def _seed_execution(
    db_session,
    tenant_id: int,
    *,
    tool_name: str = "query_courses",
    arguments: dict | None = None,
    status: str = ToolExecutionStatus.SUCCESS,
    created_at: datetime | None = None,
    session_id: str = "it-session",
    user_id: int = 1,
) -> ToolExecution:
    row = ToolExecution(
        tenant_id=tenant_id,
        user_id=user_id,
        session_id=session_id,
        tool_name=tool_name,
        arguments=arguments or {},
        status=status,
    )
    if created_at is not None:
        row.created_at = created_at
    db_session.add(row)
    await db_session.flush()
    return row


async def test_find_reusable_returns_success_within_window(db_session):
    tenant_id = await _tenant_id(db_session)
    row = await _seed_execution(db_session, tenant_id, arguments={"keyword": "瑜伽"})

    found = await ToolExecutionRepository().find_reusable(
        db_session,
        tenant_id=tenant_id,
        user_id=1,
        session_id="it-session",
        tool_name="query_courses",
        arguments={"keyword": "瑜伽"},
    )

    assert found is not None
    assert found.id == row.id


async def test_find_reusable_ignores_running(db_session):
    tenant_id = await _tenant_id(db_session)
    await _seed_execution(
        db_session, tenant_id, status=ToolExecutionStatus.RUNNING, arguments={}
    )

    found = await ToolExecutionRepository().find_reusable(
        db_session,
        tenant_id=tenant_id,
        user_id=1,
        session_id="it-session",
        tool_name="query_courses",
        arguments={},
    )

    assert found is None


async def test_find_reusable_never_reuses_write_tools(db_session):
    tenant_id = await _tenant_id(db_session)
    await _seed_execution(
        db_session, tenant_id, tool_name="create_booking", arguments={"schedule_id": 1}
    )

    found = await ToolExecutionRepository().find_reusable(
        db_session,
        tenant_id=tenant_id,
        user_id=1,
        session_id="it-session",
        tool_name="create_booking",
        arguments={"schedule_id": 1},
    )

    assert found is None


async def test_find_reusable_is_key_order_agnostic(db_session):
    tenant_id = await _tenant_id(db_session)
    row = await _seed_execution(db_session, tenant_id, arguments={"a": 1, "b": 2})

    found = await ToolExecutionRepository().find_reusable(
        db_session,
        tenant_id=tenant_id,
        user_id=1,
        session_id="it-session",
        tool_name="query_courses",
        arguments={"b": 2, "a": 1},
    )

    assert found is not None
    assert found.id == row.id


async def test_find_reusable_does_not_cross_users(db_session):
    tenant_id = await _tenant_id(db_session)
    await _seed_execution(db_session, tenant_id, user_id=1, arguments={})

    found = await ToolExecutionRepository().find_reusable(
        db_session,
        tenant_id=tenant_id,
        user_id=2,
        session_id="it-session",
        tool_name="query_courses",
        arguments={},
    )

    assert found is None


async def test_find_reusable_ignores_expired_window(db_session):
    tenant_id = await _tenant_id(db_session)
    await _seed_execution(
        db_session,
        tenant_id,
        arguments={},
        created_at=datetime.now(UTC) - timedelta(seconds=60),
    )

    found = await ToolExecutionRepository().find_reusable(
        db_session,
        tenant_id=tenant_id,
        user_id=1,
        session_id="it-session",
        tool_name="query_courses",
        arguments={},
        window_seconds=30,
    )

    assert found is None
