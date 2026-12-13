"""练习 2：扣次失败回滚测试。

验证「占名额 → 写单 → 扣次」三步在同一事务中，
扣次失败时前两步必须回滚，不留脏数据。

对应文档：05-coding-exercises.md 练习 2
核心断言：
1. 扣次异常 → HTTP 400
2. schedules.booked_count 不变（名额回滚）
3. bookings 无新增行（预约回滚）
4. membership_cards.used_credits 不变（卡状态回滚）
5. membership_card_transactions 无新增行（流水回滚）
"""

from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient

from app.modules.membership.models import CardStatus, CardType
from tests.membership_support import (
    BASE,
    cleanup,
    count_bookings_for_schedule,
    count_transactions,
    create_card,
    create_course,
    create_schedule,
    create_student,
    db_factory,
    fetch_card,
    fetch_schedule,
    future_start,
    get_seed_ids,
    login,
)
from tests.membership_support import (
    headers as auth_headers,
)


@pytest.fixture(scope="function")
async def env():
    async with db_factory() as factory:
        ids = await get_seed_ids(factory)
        yield factory, ids


def _detail(resp) -> str:
    body = resp.json()
    return body.get("msg") or body.get("detail") or ""


@pytest.mark.asyncio
async def test_booking_rollback_when_deduct_fails(client: AsyncClient, env):
    """扣次在事务中途失败：名额、预约、卡状态、流水必须全部回滚。"""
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

    student = await create_student(factory, tenant_id)
    card_id = await create_card(
        factory,
        tenant_id,
        student["user_id"],
        card_type=CardType.COUNT.value,
        status=CardStatus.ACTIVE.value,
        total_credits=4,
        used_credits=0,
        validity_days=30,
    )

    token = await login(
        client, {"phone": student["phone"], "password": student["password"]}
    )

    try:
        # 前置状态：名额 0、预约 0、卡已用 0、流水 0
        before_schedule = await fetch_schedule(factory, tenant_id, schedule_id)
        assert before_schedule.booked_count == 0

        # Mock deduct_credit 抛异常，模拟「占名额和写单都成功了，但扣次时数据库连接断开」
        with patch(
            "app.modules.membership.service.membership_card_service.deduct_credit",
            new_callable=AsyncMock,
            side_effect=Exception("模拟扣次失败：数据库连接断开"),
        ):
            resp = await client.post(
                f"{BASE}/bookings/",
                json={"schedule_id": schedule_id, "membership_card_id": card_id},
                headers=auth_headers(token),
            )

        # 应该返回错误（BusinessException → 400）
        assert resp.status_code == 400, f"预期 400，实际 {resp.status_code}: {resp.text}"

        # ===== 核心断言：四方状态全部回滚 =====

        # 1. 名额必须回滚
        after_schedule = await fetch_schedule(factory, tenant_id, schedule_id)
        assert after_schedule.booked_count == 0, (
            f"名额未回滚！booked_count={after_schedule.booked_count}，预期 0"
        )

        # 2. 预约记录必须回滚
        booking_count = await count_bookings_for_schedule(factory, tenant_id, schedule_id)
        assert booking_count == 0, (
            f"预约记录未回滚！存在 {booking_count} 条预约，预期 0"
        )

        # 3. 卡状态必须回滚
        after_card = await fetch_card(factory, tenant_id, card_id)
        assert after_card.used_credits == 0, (
            f"卡扣次未回滚！used_credits={after_card.used_credits}，预期 0"
        )

        # 4. 流水必须回滚
        tx_count = await count_transactions(factory, tenant_id, card_id)
        assert tx_count == 0, (
            f"流水未回滚！存在 {tx_count} 条流水，预期 0"
        )

    finally:
        await cleanup(
            factory,
            tenant_id,
            card_ids=[card_id],
            schedule_ids=[schedule_id],
            course_ids=[course_id],
            student_ids=[student["user_id"]],
        )


@pytest.mark.asyncio
async def test_booking_rejected_when_card_insufficient_credits(client: AsyncClient, env):
    """卡余额不足：在预检阶段就被拒绝，不会进入事务，因此无需回滚。

    这个用例验证「快路径拒绝」和「事务回滚」的区别：
    - 余额不足 → validate_card_for_booking 直接拒绝（无锁、无写入）
    - 扣次失败 → 已进入事务，必须 rollback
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

    student = await create_student(factory, tenant_id)
    # 次卡 total=1, used=1 → 余额 0
    card_id = await create_card(
        factory,
        tenant_id,
        student["user_id"],
        card_type=CardType.COUNT.value,
        status=CardStatus.ACTIVE.value,
        total_credits=1,
        used_credits=1,
        validity_days=30,
    )

    token = await login(
        client, {"phone": student["phone"], "password": student["password"]}
    )

    try:
        resp = await client.post(
            f"{BASE}/bookings/",
            json={"schedule_id": schedule_id, "membership_card_id": card_id},
            headers=auth_headers(token),
        )

        # 预检阶段拒绝
        assert resp.status_code == 400
        detail = _detail(resp)
        assert "次数" in detail or "余额" in detail or "用完" in detail, (
            f"预期余额不足相关错误，实际: {detail}"
        )

        # 确认没有产生任何写入
        schedule = await fetch_schedule(factory, tenant_id, schedule_id)
        assert schedule.booked_count == 0

        booking_count = await count_bookings_for_schedule(factory, tenant_id, schedule_id)
        assert booking_count == 0

    finally:
        await cleanup(
            factory,
            tenant_id,
            card_ids=[card_id],
            schedule_ids=[schedule_id],
            course_ids=[course_id],
            student_ids=[student["user_id"]],
        )
