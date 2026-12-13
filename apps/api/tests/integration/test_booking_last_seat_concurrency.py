"""P1/Day07 练习1：两名学员并发抢最后 1 个名额。

验收目标（对应 05-coding-exercises.md 练习 1）：
1. 只有 1 笔预约成功，另一方收到「已满」类业务错误；
2. schedules.booked_count 恰好为 1，不超卖；
3. bookings 只落 1 行；
4. 胜者扣 1 次、+1 条扣次流水；败者卡与流水均不变；
5. 同一用例可重复执行，结论稳定（由外部循环跑 20 次验证）。

口径说明：
- capacity=1 的排期 + 两名不同学员，才能同时触发「名额竞争」；
  换成同一学员会先被部分唯一索引挡住，测不到容量锁。
- 两名学员各持一张次卡（total=4 / used=3），用来验证「只有胜者扣次」。
"""

import asyncio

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


async def _book(client: AsyncClient, token: str, schedule_id: int, card_id: int):
    """以指定学员身份创建预约（不复用 Idempotency-Key：本练习测的是容量竞争）。"""
    return await client.post(
        f"{BASE}/bookings/",
        json={"schedule_id": schedule_id, "membership_card_id": card_id},
        headers=auth_headers(token),
    )


async def snapshot(
    factory,
    tenant_id: int,
    *,
    schedule_id: int,
    card_ids: dict[str, int],
) -> dict:
    """采集四方状态快照：排期名额、预约行数、每张卡的已用次数与流水数。

    对应断点问题①：四个查询分别在查什么？
    - fetch_schedule        → course_schedules.booked_count（名额事实）
    - count_bookings_for_schedule → bookings 行数（业务事实）
    - fetch_card            → membership_cards.used_credits（卡余额事实）
    - count_transactions    → membership_card_transactions 行数（扣次流水事实）
    """
    schedule = await fetch_schedule(factory, tenant_id, schedule_id)
    cards: dict[str, dict] = {}
    for name, card_id in card_ids.items():
        card = await fetch_card(factory, tenant_id, card_id)
        cards[name] = {
            "used_credits": card.used_credits,
            "tx_count": await count_transactions(factory, tenant_id, card_id),
        }
    return {
        "booked_count": schedule.booked_count,
        "booking_rows": await count_bookings_for_schedule(
            factory, tenant_id, schedule_id
        ),
        "cards": cards,
    }


@pytest.mark.asyncio
async def test_two_students_compete_for_last_seat(client: AsyncClient, env):
    factory, ids = env
    tenant_id = ids["tenant_id"]

    course_id = await create_course(factory, tenant_id)
    schedule_id = await create_schedule(
        factory,
        tenant_id,
        course_id=course_id,
        teacher_id=ids["teacher_id"],
        start_at=future_start(3),
        capacity=1,
    )

    alice = await create_student(factory, tenant_id)
    bob = await create_student(factory, tenant_id)
    card_alice = await create_card(
        factory,
        tenant_id,
        alice["user_id"],
        card_type=CardType.COUNT.value,
        status=CardStatus.ACTIVE.value,
        total_credits=4,
        used_credits=3,
        validity_days=30,
    )
    card_bob = await create_card(
        factory,
        tenant_id,
        bob["user_id"],
        card_type=CardType.COUNT.value,
        status=CardStatus.ACTIVE.value,
        total_credits=4,
        used_credits=3,
        validity_days=30,
    )

    token_alice = await login(
        client, {"phone": alice["phone"], "password": alice["password"]}
    )
    token_bob = await login(
        client, {"phone": bob["phone"], "password": bob["password"]}
    )

    try:
        before = await snapshot(
            factory,
            tenant_id,
            schedule_id=schedule_id,
            card_ids={"alice": card_alice, "bob": card_bob},
        )
        assert before == {
            "booked_count": 0,
            "booking_rows": 0,
            "cards": {
                "alice": {"used_credits": 3, "tx_count": 0},
                "bob": {"used_credits": 3, "tx_count": 0},
            },
        }, f"前置状态不符合预期: {before}"

        # 关键：两个请求真正并发发出
        resp_alice, resp_bob = await asyncio.gather(
            _book(client, token_alice, schedule_id, card_alice),
            _book(client, token_bob, schedule_id, card_bob),
        )

        statuses = sorted([resp_alice.status_code, resp_bob.status_code])
        assert statuses == [201, 400], [
            f"alice={resp_alice.status_code} {resp_alice.text}",
            f"bob={resp_bob.status_code} {resp_bob.text}",
        ]

        # 失败方可能是「预检已满」或「抢锁失败」，两种文案都含「满」，因此只断言关键词
        loser = resp_alice if resp_alice.status_code == 400 else resp_bob
        assert "满" in _detail(loser), loser.text

        after = await snapshot(
            factory,
            tenant_id,
            schedule_id=schedule_id,
            card_ids={"alice": card_alice, "bob": card_bob},
        )

        # 名额与预约行：只有 1，不超卖
        assert after["booked_count"] == 1, after
        assert after["booking_rows"] == 1, after

        # 只有胜者扣次与写流水，败者完全不变
        winner = "alice" if resp_alice.status_code == 201 else "bob"
        loser_key = "bob" if winner == "alice" else "alice"
        assert after["cards"][winner] == {"used_credits": 4, "tx_count": 1}, after
        assert after["cards"][loser_key] == {"used_credits": 3, "tx_count": 0}, after
    finally:
        await cleanup(
            factory,
            tenant_id,
            card_ids=[card_alice, card_bob],
            schedule_ids=[schedule_id],
            course_ids=[course_id],
            student_ids=[alice["user_id"], bob["user_id"]],
        )
