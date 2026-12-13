"""R07-3：幂等键与业务同事务。

核心断言（对应 service.py L360-390 的设计）：
1. 幂等记录与预约/扣次在同一事务提交 —— commit 之前，其他会话看不到这条 key
   （无 ghost key）。否则并发请求可能拿到一条「指向不存在预约」的记录。
2. 并发同 key 撞唯一约束时，输家的整个事务（预约 + 扣次 + 名额）一并回滚，
   然后重放赢家的 booking_id，绝不产生第二笔预约或重复扣次。
3. 同 key 但 request_hash 不同 → 409，防止同一 key 被复用到另一笔业务。

运行方式（在 apps/api 下）：
    TEST_DATABASE_URL=... PYTHONPATH=src .venv/bin/python -m pytest \\
        tests/rebuild/test_r07_3_idempotency_same_transaction.py -v
"""

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BusinessException
from app.core.tenant_context import set_tenant_id
from app.modules.booking.models import IdempotencyKey
from app.modules.booking.repository import IdempotencyKeyRepository
from app.modules.booking.schemas import BookingCreate
from app.modules.booking.service import (
    _IDEMPOTENCY_SCOPE_BOOKING_CREATE,
    BookingService,
)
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


@asynccontextmanager
async def session_for(factory, tenant_id: int):
    async with factory() as session:
        set_tenant_id(tenant_id)
        yield session


async def _book(
    factory,
    ids: dict,
    *,
    schedule_id: int,
    card_id: int | None = None,
    key: str | None = None,
):
    """以学员身份直调 Service 创建预约（独立 session，模拟一次请求）。"""
    async with factory() as db:
        set_tenant_id(ids["tenant_id"])
        return await BookingService().create_booking(
            db,
            BookingCreate(schedule_id=schedule_id, membership_card_id=card_id),
            student_id=ids["student_id"],
            idempotency_key=key,
        )


async def _cleanup_idempotency(factory, tenant_id: int, keys: list[str]) -> None:
    async with factory() as session:
        set_tenant_id(tenant_id)
        await session.execute(
            delete(IdempotencyKey).where(
                IdempotencyKey.tenant_id == tenant_id,
                IdempotencyKey.key.in_(keys),
            )
        )
        await session.commit()


# ---------------------------------------------------------------------------
# 测试 1：幂等记录与预约同事务 —— commit 前无 ghost key
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_idempotency_record_not_visible_before_commit(env):
    """commit 之前，独立会话查不到这条幂等 key（无 ghost key）。

    若幂等记录在独立事务/自动提交中写入，预约尚未提交时 key 已可见，
    并发请求就会重放一个指向「不存在预约」的 booking_id。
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
    )
    card_id = await create_card(
        factory,
        tenant_id,
        ids["student_id"],
        card_type=CardType.COUNT.value,
        status=CardStatus.ACTIVE.value,
        total_credits=3,
        validity_days=30,
    )
    key = f"idem-{uuid4().hex[:12]}"

    # 在 commit 处拦截：幂等记录已 flush（唯一约束已校验），但事务尚未提交。
    flushed = asyncio.Event()
    release = asyncio.Event()
    real_commit = AsyncSession.commit

    async def intercept_commit(self):
        flushed.set()
        await asyncio.wait_for(release.wait(), timeout=10)
        return await real_commit(self)

    try:
        with patch.object(AsyncSession, "commit", intercept_commit):
            task = asyncio.create_task(
                _book(factory, ids, schedule_id=schedule_id, card_id=card_id, key=key)
            )
            await asyncio.wait_for(flushed.wait(), timeout=10)

            # 独立会话查询：commit 前不可见
            async with session_for(factory, tenant_id) as db:
                record = await IdempotencyKeyRepository().get_by_key(
                    db,
                    tenant_id=tenant_id,
                    scope=_IDEMPOTENCY_SCOPE_BOOKING_CREATE,
                    key=key,
                )
            assert record is None, "commit 前不应出现 ghost key"

            release.set()
            booking = await task

        # commit 后：key 可见，且指向刚创建的预约
        async with session_for(factory, tenant_id) as db:
            record = await IdempotencyKeyRepository().get_by_key(
                db,
                tenant_id=tenant_id,
                scope=_IDEMPOTENCY_SCOPE_BOOKING_CREATE,
                key=key,
            )
        assert record is not None
        assert record.booking_id == booking.id
    finally:
        await _cleanup_idempotency(factory, tenant_id, [key])
        await cleanup(
            factory,
            tenant_id,
            card_ids=[card_id],
            schedule_ids=[schedule_id],
            course_ids=[course_id],
        )


# ---------------------------------------------------------------------------
# 测试 2：幂等记录插入失败 → 预约/扣次/名额整体回滚
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_idempotency_insert_failure_rolls_back_everything(env):
    """幂等记录写入抛 IntegrityError 时，本事务内已写的预约、扣次、名额
    必须全部回滚——这正是「同事务」的意义：绝不留下「有预约无幂等记录」
    或「扣了次但 key 没占上」的中间态。

    说明：正常并发下，advisory lock（L242）+ 拿锁后重查（L248）以及预约表
    的 (schedule_id, student_id) 唯一约束会先于幂等记录的唯一约束触发，
    所以 L379 的 IntegrityError 属于深度防御。这里直接 mock create 抛错
    来验证回滚语义。
    """
    factory, ids = env
    tenant_id = ids["tenant_id"]
    course_id = await create_course(factory, tenant_id)
    schedule_id = await create_schedule(
        factory,
        tenant_id,
        course_id=course_id,
        teacher_id=ids["teacher_id"],
        start_at=future_start(5),
    )
    card_id = await create_card(
        factory,
        tenant_id,
        ids["student_id"],
        card_type=CardType.COUNT.value,
        status=CardStatus.ACTIVE.value,
        total_credits=3,
        validity_days=30,
    )
    key = f"idem-{uuid4().hex[:12]}"

    # 记录失败前的快照，用于比对回滚效果
    schedule_before = await fetch_schedule(factory, tenant_id, schedule_id)
    card_before = await fetch_card(factory, tenant_id, card_id)
    bookings_before = await count_bookings_for_schedule(factory, tenant_id, schedule_id)
    txns_before = await count_transactions(factory, tenant_id, card_id)

    try:
        with patch.object(
            IdempotencyKeyRepository,
            "create",
            side_effect=IntegrityError(
                "duplicate key value violates unique constraint "
                '"uq_idempotency_keys_tenant_scope_key"',
                params={},
                orig=Exception(),
            ),
        ):
            with pytest.raises(BusinessException) as exc:
                await _book(
                    factory, ids, schedule_id=schedule_id, card_id=card_id, key=key
                )

        # 撞唯一约束后，_resolve_idempotent_conflict 找不到可重放记录 → 409
        assert exc.value.code == 409
        assert "幂等键" in exc.value.msg

        # 预约未落地
        assert (
            await count_bookings_for_schedule(factory, tenant_id, schedule_id)
            == bookings_before
        )
        # 名额回滚
        schedule_after = await fetch_schedule(factory, tenant_id, schedule_id)
        assert schedule_after.booked_count == schedule_before.booked_count
        # 扣次流水未增加
        assert await count_transactions(factory, tenant_id, card_id) == txns_before
        # 卡余额未变
        card_after = await fetch_card(factory, tenant_id, card_id)
        assert card_after.used_credits == card_before.used_credits
    finally:
        await _cleanup_idempotency(factory, tenant_id, [key])
        await cleanup(
            factory,
            tenant_id,
            card_ids=[card_id],
            schedule_ids=[schedule_id],
            course_ids=[course_id],
        )


# ---------------------------------------------------------------------------
# 测试 3：同 key 不同 request_hash → 409
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_same_key_different_hash_returns_409(env):
    """同一 Idempotency-Key 绑定了不同业务参数 → 409，不落第二笔预约。"""
    factory, ids = env
    tenant_id = ids["tenant_id"]
    course_id = await create_course(factory, tenant_id)
    first_schedule = await create_schedule(
        factory,
        tenant_id,
        course_id=course_id,
        teacher_id=ids["teacher_id"],
        start_at=future_start(3),
    )
    second_schedule = await create_schedule(
        factory,
        tenant_id,
        course_id=course_id,
        teacher_id=ids["teacher_id"],
        start_at=future_start(4),
    )
    key = f"idem-{uuid4().hex[:12]}"

    try:
        await _book(factory, ids, schedule_id=first_schedule, key=key)

        with pytest.raises(BusinessException) as exc:
            await _book(factory, ids, schedule_id=second_schedule, key=key)
        assert exc.value.code == 409
        assert "幂等键" in exc.value.msg

        # 第二排期没有预约
        assert (
            await count_bookings_for_schedule(factory, tenant_id, second_schedule) == 0
        )
    finally:
        await _cleanup_idempotency(factory, tenant_id, [key])
        await cleanup(
            factory,
            tenant_id,
            schedule_ids=[first_schedule, second_schedule],
            course_ids=[course_id],
        )
