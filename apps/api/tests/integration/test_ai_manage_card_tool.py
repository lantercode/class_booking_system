"""T-MA-04 manage_my_card 写工具集成测试（真实 DB / Redis）。

覆盖：
1. activate：PENDING 卡 → ACTIVE
2. unfreeze：FROZEN 卡 → ACTIVE
3. 非法 op（freeze）→ Tool 层直接 business_error，不进 Service
4. 非本人卡 → Service 抛 403/404 → business_error
5. 无可信上下文 → 拒绝
"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.ai.mcp_server import ToolContext, execute_tool, tool_context
from app.core.config import get_settings
from app.core.tenant_context import set_tenant_id
from app.modules.membership.models import (
    CardStatus,
    CardType,
    MembershipCard,
    MembershipCardTransaction,
)
from app.modules.tenant.models import Tenant
from app.modules.user.models import User

settings = get_settings()


@pytest.fixture
async def setup_env():
    engine = create_async_engine(
        settings.DATABASE_URL, echo=False, pool_size=3, max_overflow=5, pool_pre_ping=True
    )
    session_factory = async_sessionmaker(
        bind=engine, class_=AsyncSession, expire_on_commit=False
    )
    created: dict[str, list[int]] = {"cards": []}

    async with session_factory() as session:
        tenant = (
            await session.execute(select(Tenant).where(Tenant.slug == "dance-school"))
        ).scalar_one()
        student = (
            await session.execute(select(User).where(User.phone == "13900139001"))
        ).scalar_one()

        now = datetime.now(UTC)
        # 待激活卡
        pending_card = MembershipCard(
            tenant_id=tenant.id,
            student_id=student.id,
            card_type=CardType.COUNT.value,
            total_credits=10,
            used_credits=0,
            applicable_course_type_code="dance",
            status=CardStatus.PENDING.value,
            valid_from=now - timedelta(days=1),
            expire_at=now + timedelta(days=365),
        )
        # 冻结卡（frozen_until 必须设置，学员才能主动解冻）
        frozen_card = MembershipCard(
            tenant_id=tenant.id,
            student_id=student.id,
            card_type=CardType.COUNT.value,
            total_credits=10,
            used_credits=0,
            applicable_course_type_code="dance",
            status=CardStatus.FROZEN.value,
            frozen_at=now - timedelta(days=2),
            frozen_until=now + timedelta(days=5),
            frozen_remaining_days=360,
            frozen_reason="测试冻结",
            valid_from=now - timedelta(days=1),
            expire_at=now + timedelta(days=365),
        )
        session.add_all([pending_card, frozen_card])
        await session.flush()
        created["cards"].extend([pending_card.id, frozen_card.id])
        await session.commit()

        set_tenant_id(tenant.id)
        yield {
            "session_factory": session_factory,
            "tenant_id": tenant.id,
            "student_id": student.id,
            "pending_card_id": pending_card.id,
            "frozen_card_id": frozen_card.id,
        }
        set_tenant_id(None)

    # 清理
    async with session_factory() as session:
        if created["cards"]:
            await session.execute(
                MembershipCardTransaction.__table__.delete().where(
                    MembershipCardTransaction.card_id.in_(created["cards"])
                )
            )
            await session.execute(
                MembershipCard.__table__.delete().where(
                    MembershipCard.id.in_(created["cards"])
                )
            )
        await session.commit()
    await engine.dispose()


@pytest.mark.asyncio
async def test_activate_card_success(setup_env):
    env = setup_env
    ctx = ToolContext(
        user_id=env["student_id"],
        tenant_id=env["tenant_id"],
        idempotency_key=f"test-activate-{uuid4().hex}",
    )
    with tool_context(ctx):
        outcome = await execute_tool(
            "manage_my_card",
            {"card_id": env["pending_card_id"], "op": "activate"},
        )
    assert outcome.kind == "success", outcome.text
    assert "激活成功" in outcome.text

    async with env["session_factory"]() as session:
        card = await session.get(MembershipCard, env["pending_card_id"])
        assert card.status == CardStatus.ACTIVE.value


@pytest.mark.asyncio
async def test_unfreeze_card_success(setup_env):
    env = setup_env
    ctx = ToolContext(
        user_id=env["student_id"],
        tenant_id=env["tenant_id"],
        idempotency_key=f"test-unfreeze-{uuid4().hex}",
    )
    with tool_context(ctx):
        outcome = await execute_tool(
            "manage_my_card",
            {"card_id": env["frozen_card_id"], "op": "unfreeze"},
        )
    assert outcome.kind == "success", outcome.text
    assert "解冻成功" in outcome.text

    async with env["session_factory"]() as session:
        card = await session.get(MembershipCard, env["frozen_card_id"])
        assert card.status == CardStatus.ACTIVE.value


@pytest.mark.asyncio
async def test_invalid_op_rejected_at_tool_layer(setup_env):
    """op 非法值（如 freeze）直接在 Tool 层拒绝，不进 Service。"""
    env = setup_env
    ctx = ToolContext(user_id=env["student_id"], tenant_id=env["tenant_id"])
    with tool_context(ctx):
        outcome = await execute_tool(
            "manage_my_card",
            {"card_id": env["pending_card_id"], "op": "freeze"},
        )
    assert outcome.kind == "business_error"
    assert outcome.code == 400
    assert "activate" in outcome.text or "unfreeze" in outcome.text


@pytest.mark.asyncio
async def test_not_own_card_denied(setup_env):
    """非本人卡 → Service 抛 403/404 → business_error（不泄露存在性）。"""
    env = setup_env
    ctx = ToolContext(user_id=env["student_id"], tenant_id=env["tenant_id"])
    with tool_context(ctx):
        outcome = await execute_tool(
            "manage_my_card",
            {"card_id": 999999, "op": "activate"},
        )
    assert outcome.kind == "business_error"
    assert "Traceback" not in outcome.text


@pytest.mark.asyncio
async def test_manage_card_requires_authentication():
    outcome = await execute_tool(
        "manage_my_card", {"card_id": 1, "op": "activate"}
    )
    assert outcome.kind == "business_error"
    assert outcome.code == 401
