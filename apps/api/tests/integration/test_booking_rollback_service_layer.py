"""练习 3：扣次失败回滚（Service 层直连 + 幂等键）。

在练习 2（HTTP 层）基础上补齐 F07-03 的两个缺口：
1. 传 Idempotency-Key，断言扣次失败后「幂等记录不存在」；
2. 直连 BookingService，把观察点落在 service.py:312-358 的 rollback。

核心断言（对应 F07-03）：
- 扣次异常 → BusinessException 400
- schedules.booked_count 不变（名额回滚）
- bookings 无新增行（预约回滚）
- membership_card_transactions 无新增行（流水回滚）
- idempotency_keys 无该 key（幂等记录未写入 / 已回滚）
"""

from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from app.core.exceptions import BusinessException, DanceSaasException
from app.core.tenant_context import set_tenant_id
from app.modules.booking.models import IdempotencyKey
from app.modules.booking.schemas import BookingCreate
from app.modules.booking.service import _IDEMPOTENCY_SCOPE_BOOKING_CREATE, BookingService
from app.modules.membership.models import CardStatus, CardType
from tests.membership_support import (
    cleanup,
    count_bookings_for_schedule,
    count_transactions,
    create_card,
    create_course,
    create_schedule,
    db_factory,
    fetch_card,
    fetch_schedule,
    future_start,
    get_seed_ids,
)


@pytest.fixture(scope="function")
async def env():
    async with db_factory() as factory:
        ids = await get_seed_ids(factory)
        yield factory, ids


async def _count_idempotency_keys(factory, tenant_id: int, key: str) -> int:
    async with factory() as session:
        set_tenant_id(tenant_id)
        result = await session.execute(
            select(IdempotencyKey).where(
                IdempotencyKey.tenant_id == tenant_id,
                IdempotencyKey.scope == _IDEMPOTENCY_SCOPE_BOOKING_CREATE,
                IdempotencyKey.key == key,
            )
        )
        return len(result.scalars().all())


# ---------------------------------------------------------------------------
# 用例 1：扣次抛异常 → 预约 / 名额 / 流水 / 幂等记录全部回滚
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_deduct_failure_rolls_back_everything_including_idempotency(env):
    """占名额 + 写预约成功后，扣次抛异常：整个事务回滚。

    关键点：幂等记录插入在扣次之后（service.py:363），扣次失败时它还没写；
    但回滚必须把已写的名额、预约一起撤销，且不能留下孤儿幂等记录。
    """
    factory, ids = env
    tenant_id = ids["tenant_id"]

    course_id = await create_course(factory, tenant_id)
    schedule_id = await create_schedule(
        factory,
        tenant_id,
        course_id=course_id,
        teacher_id=ids["teacher_id"],
        start_at=future_start(3),
        capacity=10,
    )
    card_id = await create_card(
        factory,
        tenant_id,
        ids["student_id"],
        card_type=CardType.COUNT.value,
        status=CardStatus.ACTIVE.value,
        total_credits=4,
        validity_days=30,
    )
    key = f"idem-rollback-{id(env)}"

    # 前置快照
    before = {
        "booked_count": (await fetch_schedule(factory, tenant_id, schedule_id)).booked_count,
        "bookings": await count_bookings_for_schedule(factory, tenant_id, schedule_id),
        "txns": await count_transactions(factory, tenant_id, card_id),
        "used_credits": (await fetch_card(factory, tenant_id, card_id)).used_credits,
        "idem_keys": await _count_idempotency_keys(factory, tenant_id, key),
    }

    try:
        with patch(
            "app.modules.membership.service.membership_card_service.deduct_credit",
            new_callable=AsyncMock,
            side_effect=Exception("模拟扣次失败：数据库连接断开"),
        ):
            async with factory() as db:
                set_tenant_id(tenant_id)
                with pytest.raises(BusinessException) as exc:
                    await BookingService().create_booking(
                        db,
                        BookingCreate(
                            schedule_id=schedule_id, membership_card_id=card_id
                        ),
                        student_id=ids["student_id"],
                        idempotency_key=key,
                    )

        assert exc.value.code == 400

        # ===== 五方状态全部回滚 =====
        after_schedule = await fetch_schedule(factory, tenant_id, schedule_id)
        assert after_schedule.booked_count == before["booked_count"], "名额未回滚"

        assert (
            await count_bookings_for_schedule(factory, tenant_id, schedule_id)
            == before["bookings"]
        ), "预约未回滚"

        assert (
            await count_transactions(factory, tenant_id, card_id) == before["txns"]
        ), "流水未回滚"

        after_card = await fetch_card(factory, tenant_id, card_id)
        assert after_card.used_credits == before["used_credits"], "卡余额未回滚"

        assert (
            await _count_idempotency_keys(factory, tenant_id, key)
            == before["idem_keys"]
        ), "幂等记录残留（扣次失败不应写入幂等键）"

    finally:
        await cleanup(
            factory,
            tenant_id,
            card_ids=[card_id],
            schedule_ids=[schedule_id],
            course_ids=[course_id],
        )


# ---------------------------------------------------------------------------
# 用例 2：卡余额不足 → 预检阶段拒绝，无任何写入
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_insufficient_credits_rejected_before_transaction(env):
    """卡余额不足在 validate_card_for_booking（L219-238）就被拒绝，
    根本不进入占名额/写预约/扣次的事务，因此连幂等记录都不会尝试写。
    """
    factory, ids = env
    tenant_id = ids["tenant_id"]

    course_id = await create_course(factory, tenant_id)
    schedule_id = await create_schedule(
        factory,
        tenant_id,
        course_id=course_id,
        teacher_id=ids["teacher_id"],
        start_at=future_start(3),
        capacity=10,
    )
    # 次卡 total=1, used=1 → 余额 0
    card_id = await create_card(
        factory,
        tenant_id,
        ids["student_id"],
        card_type=CardType.COUNT.value,
        status=CardStatus.ACTIVE.value,
        total_credits=1,
        used_credits=1,
        validity_days=30,
    )
    key = f"idem-no-balance-{id(env)}"

    try:
        async with factory() as db:
            set_tenant_id(tenant_id)
            with pytest.raises(DanceSaasException) as exc:
                await BookingService().create_booking(
                    db,
                    BookingCreate(
                        schedule_id=schedule_id, membership_card_id=card_id
                    ),
                    student_id=ids["student_id"],
                    idempotency_key=key,
                )

        # 预检拒绝：400，错误信息与次数/余额相关
        assert exc.value.code == 400
        assert any(
            kw in exc.value.msg for kw in ("次数", "余额", "用完")
        ), f"预期余额不足错误，实际: {exc.value.msg}"

        # 没有任何写入
        schedule = await fetch_schedule(factory, tenant_id, schedule_id)
        assert schedule.booked_count == 0
        assert await count_bookings_for_schedule(factory, tenant_id, schedule_id) == 0
        assert await _count_idempotency_keys(factory, tenant_id, key) == 0

    finally:
        await cleanup(
            factory,
            tenant_id,
            card_ids=[card_id],
            schedule_ids=[schedule_id],
            course_ids=[course_id],
        )
