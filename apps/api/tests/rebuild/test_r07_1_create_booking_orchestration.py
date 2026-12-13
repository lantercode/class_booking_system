"""R07-1 影子重建：create_booking_with_outcome 的整体编排与事务边界。

训练规则（day07.md §6.1 / 05-coding-exercises.md B2）：
- 只允许修改 shadow_create_booking 的函数体；
- 写之前不要打开 service.py:135-400；
- 6 个用例全部通过后，再对照真实实现记录差异。

先回答（写进注释或口头说清）：
1. 为什么拿到学员级 advisory lock 之后必须再查一次幂等记录？
2. 扣次失败时，哪几张表的数据必须回滚？

差分方式：每个用例在两组等价数据上分别跑「真实实现」与「影子实现」，
比较（返回码, 是否重放）与 DB 终态探针（名额/预约数/流水数/卡余额/幂等记录）。

运行方式（在 apps/api 下）：
    TEST_DATABASE_URL=... PYTHONPATH=src .venv/bin/python -m pytest \\
        tests/rebuild/test_r07_1_create_booking_orchestration.py -v
"""

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BusinessException, NotFoundException, ValidationException
from app.core.tenant_context import set_tenant_id
from app.modules.booking.models import (
    Booking,
    BookingSource,
    BookingStatus,
    IdempotencyKey,
)
from app.modules.booking.repository import IdempotencyKeyRepository
from app.modules.booking.schemas import BookingCreate
from app.modules.booking.service import (
    _IDEMPOTENCY_SCOPE_BOOKING_CREATE,
    BookingCreateOutcome,
    BookingService,
    _booking_request_hash,
)
from app.modules.membership.models import CardStatus, CardType
from app.modules.membership.service import membership_card_service
from app.modules.schedule.models import ScheduleStatus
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

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 影子实现（你写）
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class ShadowResult:
    """影子实现的返回：只保留差分需要的字段。"""

    booking_id: int
    replayed: bool = False


async def shadow_create_booking(
    db: AsyncSession,
    data: BookingCreate,
    student_id: int,
    idempotency_key: str | None = None,
) -> ShadowResult:
    service = BookingService()

    # 1. 读排期
    schedule = await service.schedule_repo.get_by_id(db, data.schedule_id)
    if schedule is None:
        raise NotFoundException("排期不存在")

    course = await service.course_service.get_course_by_id(db, schedule.course_id)

    # 2. 幂等预检
    request_hash = None
    if idempotency_key:
        request_hash = _booking_request_hash(
            schedule_id=data.schedule_id,
            student_id=student_id,
            membership_card_id=data.membership_card_id,
            source=data.source or BookingSource.SELF.value,
        )
        replay = await service._lookup_idempotent_replay(
            db,
            tenant_id=schedule.tenant_id,
            key=idempotency_key,
            request_hash=request_hash,
        )
        if replay is not None:
            return ShadowResult(booking_id=replay.booking.id, replayed=replay.replayed)

    # 3. 业务校验
    if schedule.status != ScheduleStatus.NORMAL.value:
        raise BusinessException("该排期已取消或已完成，无法预约", code=400)

    if schedule.booked_count >= schedule.capacity:
        raise BusinessException("该排期已约满", code=400)

    now = datetime.now(UTC)

    if schedule.start_at and now > schedule.start_at:
        raise BusinessException("该课程已开始，无法预约", code=400)

    max_booking_date = now + timedelta(days=14)
    if schedule.start_at and schedule.start_at > max_booking_date:
        raise BusinessException("只能预约未来两周内的课程", code=400)

    if schedule.booking_opens_at and now < schedule.booking_opens_at:
        raise BusinessException("预约尚未开放", code=400)
    if schedule.booking_closes_at and now > schedule.booking_closes_at:
        raise BusinessException("预约已截止", code=400)

    # 重复预约检查（命中时再试一次幂等重放）
    existing = await service.repo.find_active_booking(db, data.schedule_id, student_id)
    if existing is not None:
        if idempotency_key and request_hash is not None:
            replay = await service._lookup_idempotent_replay(
                db,
                tenant_id=schedule.tenant_id,
                key=idempotency_key,
                request_hash=request_hash,
            )
            if replay is not None:
                return ShadowResult(booking_id=replay.booking.id, replayed=replay.replayed)
        raise BusinessException("您已预约该排期，请勿重复预约", code=400)

    # 4. 会员卡校验（私教课无卡拒绝；有卡时只读快路径）
    if data.membership_card_id is None and course.course_type_code == "private":
        raise BusinessException("私教课需要使用私教次卡预约，请先选择私教卡", code=400)

    card_validation: dict[str, Any] | None = None
    if data.membership_card_id is not None:
        try:
            card_validation = await membership_card_service.validate_card_for_booking(
                db,
                card_id=data.membership_card_id,
                tenant_id=schedule.tenant_id,
                student_id=student_id,
                schedule_id=data.schedule_id,
                schedule_start_at=schedule.start_at,
                course_id=schedule.course_id,
                course_type_code=course.course_type_code,
            )
        except HTTPException as e:
            raise BusinessException(str(e.detail), code=e.status_code)

    # 5. 学员级 advisory lock
    await service.repo.lock_student_booking_scope(
        db,
        tenant_id=schedule.tenant_id,
        student_id=student_id,
    )

    # 6. 锁后重查幂等 + 时间冲突
    if idempotency_key and request_hash is not None:
        replay = await service._lookup_idempotent_replay(
            db,
            tenant_id=schedule.tenant_id,
            key=idempotency_key,
            request_hash=request_hash,
        )
        if replay is not None:
            return ShadowResult(booking_id=replay.booking.id, replayed=replay.replayed)

    conflict = await service.repo.find_overlapping_active_booking(
        db,
        student_id=student_id,
        start_at=schedule.start_at,
        end_at=schedule.end_at,
    )
    if conflict:
        raise BusinessException("该时间段已有其他课程预约", code=400)

    # 7. 占名额
    success = await service.schedule_repo.increment_booked_count(db, data.schedule_id)
    if not success:
        raise BusinessException("预约失败，排期可能已满或已取消", code=400)

    # 8. 写预约
    source = data.source or BookingSource.SELF.value
    if source not in [s.value for s in BookingSource]:
        raise ValidationException(f"无效的预约来源: {source}")

    booking_data: dict[str, Any] = {
        "schedule_id": data.schedule_id,
        "student_id": student_id,
        "status": BookingStatus.BOOKED.value,
        "source": source,
    }
    if data.membership_card_id is not None:
        booking_data["membership_card_id"] = data.membership_card_id

    try:
        booking = await service.repo.create(db, booking_data, auto_commit=False)
        await db.flush()
    except IntegrityError as e:
        await db.rollback()
        err_msg = str(e).lower()
        if "uq_bookings_schedule_student_active" in err_msg or "duplicate key" in err_msg:
            raise BusinessException("您已预约该排期，请勿重复预约", code=400)
        if "chk_schedule_capacity" in err_msg:
            raise BusinessException("该排期已约满", code=400)
        raise BusinessException("预约失败，请稍后重试", code=400)

    # 9. 扣次
    if data.membership_card_id and card_validation:
        tenant_id = booking.tenant_id
        deduct_idempotency_key = f"booking_{booking.id}_deduct"
        try:
            if card_validation["deduct"]:
                await membership_card_service.deduct_credit(
                    db,
                    card_id=data.membership_card_id,
                    tenant_id=tenant_id,
                    booking_id=booking.id,
                    idempotency_key=deduct_idempotency_key,
                    check_at=schedule.start_at,
                )
            elif (
                card_validation["card_type"] == CardType.PERIOD.value
                and card_validation["status"] == CardStatus.PENDING.value
                and card_validation["valid_from"] is None
            ):
                anchor_start_at = await service.repo.get_earliest_card_booking_start(
                    db, data.membership_card_id, tenant_id
                )
                await membership_card_service.validate_period_card_booking(
                    db,
                    card_id=data.membership_card_id,
                    tenant_id=tenant_id,
                    student_id=student_id,
                    schedule_start_at=schedule.start_at,
                    anchor_start_at=anchor_start_at,
                )
        except HTTPException as e:
            await db.rollback()
            raise BusinessException(str(e.detail), code=e.status_code)
        except BusinessException:
            await db.rollback()
            raise
        except Exception:
            await db.rollback()
            raise BusinessException("会员卡校验失败，预约已撤销", code=400)

    # 10. 写幂等记录（与业务同事务）
    if idempotency_key and request_hash is not None:
        tenant_id = schedule.tenant_id
        try:
            await service.idempotency_repo.create(
                db,
                {
                    "scope": _IDEMPOTENCY_SCOPE_BOOKING_CREATE,
                    "key": idempotency_key,
                    "request_hash": request_hash,
                    "booking_id": booking.id,
                },
                auto_commit=False,
                auto_refresh=False,
            )
            await db.flush()
        except IntegrityError:
            await db.rollback()
            resolved = await service._resolve_idempotent_conflict(
                db,
                tenant_id=tenant_id,
                key=idempotency_key,
                request_hash=request_hash,
            )
            return ShadowResult(booking_id=resolved.booking.id, replayed=resolved.replayed)

    # 11. commit
    await db.commit()
    await db.refresh(booking)

    return ShadowResult(booking_id=booking.id, replayed=False)


# ---------------------------------------------------------------------------
# 差分基础设施（我提供）
# ---------------------------------------------------------------------------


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


@dataclass
class Outcome:
    """差分比较用：真实/影子都归一化成它。"""

    code: int  # 0=成功，其余为业务错误码
    replayed: bool = False
    booking_id: int | None = None
    msg: str = ""


def _real_to_outcome(outcome: BookingCreateOutcome) -> Outcome:
    return Outcome(
        code=0,
        replayed=outcome.replayed,
        booking_id=outcome.booking.id,
    )


async def _run_real(factory, tenant_id: int, data: BookingCreate, student_id: int, key: str | None):
    async with factory() as db:
        set_tenant_id(tenant_id)
        try:
            outcome = await BookingService().create_booking_with_outcome(
                db, data, student_id=student_id, idempotency_key=key
            )
            return _real_to_outcome(outcome)
        except BusinessException as e:
            return Outcome(code=e.code, msg=e.msg)


async def _run_shadow(factory, tenant_id: int, data: BookingCreate, student_id: int, key: str | None):
    async with factory() as db:
        set_tenant_id(tenant_id)
        try:
            result = await shadow_create_booking(db, data, student_id, key)
            return Outcome(code=0, replayed=result.replayed, booking_id=result.booking_id)
        except BusinessException as e:
            return Outcome(code=e.code, msg=e.msg)


async def _probe(factory, tenant_id: int, schedule_ids: list[int], card_id: int | None, key: str | None) -> tuple:
    """采集 DB 终态，真实/影子两边必须完全一致。"""
    booked = []
    bookings_total = 0
    for sid in schedule_ids:
        schedule = await fetch_schedule(factory, tenant_id, sid)
        booked.append(schedule.booked_count)
        bookings_total += await count_bookings_for_schedule(factory, tenant_id, sid)

    txns = await count_transactions(factory, tenant_id, card_id) if card_id else 0
    used = (await fetch_card(factory, tenant_id, card_id)).used_credits if card_id else 0

    idem_exists = False
    idem_points_to_live_booking = False
    if key:
        async with session_for(factory, tenant_id) as db:
            record = await IdempotencyKeyRepository().get_by_key(
                db, tenant_id=tenant_id, scope=_IDEMPOTENCY_SCOPE_BOOKING_CREATE, key=key
            )
        if record is not None:
            idem_exists = True
            if record.booking_id is not None:
                async with session_for(factory, tenant_id) as db:
                    live = (
                        await db.execute(select(Booking.id).where(Booking.id == record.booking_id))
                    ).scalar_one_or_none()
                idem_points_to_live_booking = live is not None

    return (
        tuple(booked),
        bookings_total,
        txns,
        used,
        idem_exists,
        idem_points_to_live_booking,
    )


async def _cleanup_idempotency(factory, tenant_id: int, keys: list[str]) -> None:
    async with factory() as session:
        set_tenant_id(tenant_id)
        await session.execute(
            delete(IdempotencyKey).where(
                IdempotencyKey.tenant_id == tenant_id, IdempotencyKey.key.in_(keys)
            )
        )
        await session.commit()


async def _cleanup_schedule_jobs(factory, tenant_id: int, schedule_ids: list[int]) -> None:
    async with factory() as session:
        set_tenant_id(tenant_id)
        for sid in schedule_ids:
            await session.execute(
                text(
                    "DELETE FROM job_queue WHERE tenant_id = :tid "
                    "AND idempotency_key LIKE :key"
                ),
                {"tid": tenant_id, "key": f"schedule:{sid}:%"},
            )
        await session.commit()


async def _make_card(factory, tenant_id: int, student_id: int, *, total: int = 3, used: int = 0) -> int:
    return await create_card(
        factory,
        tenant_id,
        student_id,
        card_type=CardType.COUNT.value,
        status=CardStatus.ACTIVE.value,
        total_credits=total,
        used_credits=used,
        validity_days=30,
    )


async def _make_schedule(factory, ids, course_id: int, *, days: int = 3, capacity: int = 10) -> int:
    return await create_schedule(
        factory,
        ids["tenant_id"],
        course_id=course_id,
        teacher_id=ids["teacher_id"],
        start_at=future_start(days),
        capacity=capacity,
    )


async def _force_booked(factory, tenant_id: int, schedule_id: int, value: int) -> None:
    from app.modules.schedule.models import CourseSchedule

    async with session_for(factory, tenant_id) as db:
        schedule = (
            await db.execute(select(CourseSchedule).where(CourseSchedule.id == schedule_id))
        ).scalar_one()
        schedule.booked_count = value
        await db.commit()


# ---------------------------------------------------------------------------
# 用例 1：新预约（带幂等键）—— 成功、非重放、四方一致
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_case1_new_booking(env):
    factory, ids = env
    tid = ids["tenant_id"]
    student = ids["student_id"]

    real_course = await create_course(factory, tid)
    real_schedule = await _make_schedule(factory, ids, real_course)
    real_card = await _make_card(factory, tid, student)
    real_key = f"r071-new-real-{uuid4().hex[:8]}"

    shadow_course = await create_course(factory, tid)
    shadow_schedule = await _make_schedule(factory, ids, shadow_course, days=10)
    shadow_card = await _make_card(factory, tid, student)
    shadow_key = f"r071-new-shadow-{uuid4().hex[:8]}"

    try:
        real = await _run_real(factory, tid, BookingCreate(schedule_id=real_schedule, membership_card_id=real_card), student, real_key)
        shadow = await _run_shadow(factory, tid, BookingCreate(schedule_id=shadow_schedule, membership_card_id=shadow_card), student, shadow_key)

        assert (real.code, real.replayed) == (shadow.code, shadow.replayed) == (0, False)
        assert real.booking_id is not None and shadow.booking_id is not None

        real_probe = await _probe(factory, tid, [real_schedule], real_card, real_key)
        shadow_probe = await _probe(factory, tid, [shadow_schedule], shadow_card, shadow_key)
        assert real_probe == shadow_probe
        # 显式期望：名额 1、预约 1、流水 1、卡已用 1、幂等记录指向有效预约
        assert real_probe[:5] == ((1,), 1, 1, 1, True)
        assert real_probe[5] is True
    finally:
        await _cleanup_idempotency(factory, tid, [real_key, shadow_key])
        await _cleanup_schedule_jobs(factory, tid, [real_schedule, shadow_schedule])
        await cleanup(factory, tid, card_ids=[real_card, shadow_card],
                      schedule_ids=[real_schedule, shadow_schedule],
                      course_ids=[real_course, shadow_course])


# ---------------------------------------------------------------------------
# 用例 2：同 key 同参重放 —— 第二次返回同一预约，不重复占名额/扣次
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_case2_replay_same_key(env):
    factory, ids = env
    tid = ids["tenant_id"]
    student = ids["student_id"]

    real_course = await create_course(factory, tid)
    real_schedule = await _make_schedule(factory, ids, real_course)
    real_card = await _make_card(factory, tid, student)
    real_key = f"r071-replay-real-{uuid4().hex[:8]}"

    shadow_course = await create_course(factory, tid)
    shadow_schedule = await _make_schedule(factory, ids, shadow_course, days=10)
    shadow_card = await _make_card(factory, tid, student)
    shadow_key = f"r071-replay-shadow-{uuid4().hex[:8]}"

    try:
        real1 = await _run_real(factory, tid, BookingCreate(schedule_id=real_schedule, membership_card_id=real_card), student, real_key)
        real2 = await _run_real(factory, tid, BookingCreate(schedule_id=real_schedule, membership_card_id=real_card), student, real_key)
        shadow1 = await _run_shadow(factory, tid, BookingCreate(schedule_id=shadow_schedule, membership_card_id=shadow_card), student, shadow_key)
        shadow2 = await _run_shadow(factory, tid, BookingCreate(schedule_id=shadow_schedule, membership_card_id=shadow_card), student, shadow_key)

        assert (real2.code, real2.replayed) == (shadow2.code, shadow2.replayed) == (0, True)
        assert real1.booking_id == real2.booking_id
        assert shadow1.booking_id == shadow2.booking_id

        real_probe = await _probe(factory, tid, [real_schedule], real_card, real_key)
        shadow_probe = await _probe(factory, tid, [shadow_schedule], shadow_card, shadow_key)
        assert real_probe == shadow_probe == ((1,), 1, 1, 1, True, True)
    finally:
        await _cleanup_idempotency(factory, tid, [real_key, shadow_key])
        await _cleanup_schedule_jobs(factory, tid, [real_schedule, shadow_schedule])
        await cleanup(factory, tid, card_ids=[real_card, shadow_card],
                      schedule_ids=[real_schedule, shadow_schedule],
                      course_ids=[real_course, shadow_course])


# ---------------------------------------------------------------------------
# 用例 3：同 key 异参 —— 409，不产生第二笔预约
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_case3_same_key_diff_params_409(env):
    factory, ids = env
    tid = ids["tenant_id"]
    student = ids["student_id"]

    real_course = await create_course(factory, tid)
    real_s1 = await _make_schedule(factory, ids, real_course, days=3)
    real_s2 = await _make_schedule(factory, ids, real_course, days=4)
    real_key = f"r071-conflict-real-{uuid4().hex[:8]}"

    shadow_course = await create_course(factory, tid)
    shadow_s1 = await _make_schedule(factory, ids, shadow_course, days=10)
    shadow_s2 = await _make_schedule(factory, ids, shadow_course, days=11)
    shadow_key = f"r071-conflict-shadow-{uuid4().hex[:8]}"

    try:
        await _run_real(factory, tid, BookingCreate(schedule_id=real_s1), student, real_key)
        real2 = await _run_real(factory, tid, BookingCreate(schedule_id=real_s2), student, real_key)

        await _run_shadow(factory, tid, BookingCreate(schedule_id=shadow_s1), student, shadow_key)
        shadow2 = await _run_shadow(factory, tid, BookingCreate(schedule_id=shadow_s2), student, shadow_key)

        assert real2.code == shadow2.code == 409

        real_probe = await _probe(factory, tid, [real_s1, real_s2], None, real_key)
        shadow_probe = await _probe(factory, tid, [shadow_s1, shadow_s2], None, shadow_key)
        assert real_probe == shadow_probe
        # 第一排期 1 笔、第二排期 0 笔；幂等记录存在且指向有效预约
        assert real_probe == ((1, 0), 1, 0, 0, True, True)
    finally:
        await _cleanup_idempotency(factory, tid, [real_key, shadow_key])
        await _cleanup_schedule_jobs(factory, tid, [real_s1, real_s2, shadow_s1, shadow_s2])
        await cleanup(factory, tid, schedule_ids=[real_s1, real_s2, shadow_s1, shadow_s2],
                      course_ids=[real_course, shadow_course])


# ---------------------------------------------------------------------------
# 用例 4：满员 —— 400，无任何写入
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_case4_schedule_full(env):
    factory, ids = env
    tid = ids["tenant_id"]
    student = ids["student_id"]

    real_course = await create_course(factory, tid)
    real_schedule = await _make_schedule(factory, ids, real_course, capacity=1)
    real_card = await _make_card(factory, tid, student)
    real_key = f"r071-full-real-{uuid4().hex[:8]}"

    shadow_course = await create_course(factory, tid)
    shadow_schedule = await _make_schedule(factory, ids, shadow_course, capacity=1, days=10)
    shadow_card = await _make_card(factory, tid, student)
    shadow_key = f"r071-full-shadow-{uuid4().hex[:8]}"

    try:
        await _force_booked(factory, tid, real_schedule, 1)
        await _force_booked(factory, tid, shadow_schedule, 1)

        real = await _run_real(factory, tid, BookingCreate(schedule_id=real_schedule, membership_card_id=real_card), student, real_key)
        shadow = await _run_shadow(factory, tid, BookingCreate(schedule_id=shadow_schedule, membership_card_id=shadow_card), student, shadow_key)

        assert real.code == shadow.code == 400

        real_probe = await _probe(factory, tid, [real_schedule], real_card, real_key)
        shadow_probe = await _probe(factory, tid, [shadow_schedule], shadow_card, shadow_key)
        assert real_probe == shadow_probe
        # 名额保持 1、无预约、无流水、无幂等记录
        assert real_probe == ((1,), 0, 0, 0, False, False)
    finally:
        await _cleanup_idempotency(factory, tid, [real_key, shadow_key])
        await _cleanup_schedule_jobs(factory, tid, [real_schedule, shadow_schedule])
        await cleanup(factory, tid, card_ids=[real_card, shadow_card],
                      schedule_ids=[real_schedule, shadow_schedule],
                      course_ids=[real_course, shadow_course])


# ---------------------------------------------------------------------------
# 用例 5：扣次失败 —— 400，名额/预约/流水/幂等记录全部回滚
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_case5_deduct_failure_rollback(env):
    factory, ids = env
    tid = ids["tenant_id"]
    student = ids["student_id"]

    real_course = await create_course(factory, tid)
    real_schedule = await _make_schedule(factory, ids, real_course)
    real_card = await _make_card(factory, tid, student)
    real_key = f"r071-deduct-real-{uuid4().hex[:8]}"

    shadow_course = await create_course(factory, tid)
    shadow_schedule = await _make_schedule(factory, ids, shadow_course, days=10)
    shadow_card = await _make_card(factory, tid, student)
    shadow_key = f"r071-deduct-shadow-{uuid4().hex[:8]}"

    try:
        with patch(
            "app.modules.membership.service.membership_card_service.deduct_credit",
            new_callable=AsyncMock,
            side_effect=Exception("模拟扣次失败"),
        ):
            real = await _run_real(factory, tid, BookingCreate(schedule_id=real_schedule, membership_card_id=real_card), student, real_key)
            shadow = await _run_shadow(factory, tid, BookingCreate(schedule_id=shadow_schedule, membership_card_id=shadow_card), student, shadow_key)

        assert real.code == shadow.code == 400

        real_probe = await _probe(factory, tid, [real_schedule], real_card, real_key)
        shadow_probe = await _probe(factory, tid, [shadow_schedule], shadow_card, shadow_key)
        assert real_probe == shadow_probe
        # 全部回滚：名额 0、无预约、无流水、卡未用、无幂等记录
        assert real_probe == ((0,), 0, 0, 0, False, False)
    finally:
        await _cleanup_idempotency(factory, tid, [real_key, shadow_key])
        await _cleanup_schedule_jobs(factory, tid, [real_schedule, shadow_schedule])
        await cleanup(factory, tid, card_ids=[real_card, shadow_card],
                      schedule_ids=[real_schedule, shadow_schedule],
                      course_ids=[real_course, shadow_course])


# ---------------------------------------------------------------------------
# 用例 6：并发同 key —— 两请求返回同一预约，只落 1 笔
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_case6_concurrent_same_key(env):
    factory, ids = env
    tid = ids["tenant_id"]
    student = ids["student_id"]

    real_course = await create_course(factory, tid)
    real_schedule = await _make_schedule(factory, ids, real_course)
    real_card = await _make_card(factory, tid, student)
    real_key = f"r071-conc-real-{uuid4().hex[:8]}"

    shadow_course = await create_course(factory, tid)
    shadow_schedule = await _make_schedule(factory, ids, shadow_course, days=10)
    shadow_card = await _make_card(factory, tid, student)
    shadow_key = f"r071-conc-shadow-{uuid4().hex[:8]}"

    try:
        real_pair = await asyncio.gather(
            _run_real(factory, tid, BookingCreate(schedule_id=real_schedule, membership_card_id=real_card), student, real_key),
            _run_real(factory, tid, BookingCreate(schedule_id=real_schedule, membership_card_id=real_card), student, real_key),
        )
        shadow_pair = await asyncio.gather(
            _run_shadow(factory, tid, BookingCreate(schedule_id=shadow_schedule, membership_card_id=shadow_card), student, shadow_key),
            _run_shadow(factory, tid, BookingCreate(schedule_id=shadow_schedule, membership_card_id=shadow_card), student, shadow_key),
        )

        # 两边都应两请求成功且指向同一笔预约
        assert all(o.code == 0 for o in real_pair), [o.code for o in real_pair]
        assert all(o.code == 0 for o in shadow_pair), [o.code for o in shadow_pair]
        assert real_pair[0].booking_id == real_pair[1].booking_id
        assert shadow_pair[0].booking_id == shadow_pair[1].booking_id

        real_probe = await _probe(factory, tid, [real_schedule], real_card, real_key)
        shadow_probe = await _probe(factory, tid, [shadow_schedule], shadow_card, shadow_key)
        assert real_probe == shadow_probe == ((1,), 1, 1, 1, True, True)
    finally:
        await _cleanup_idempotency(factory, tid, [real_key, shadow_key])
        await _cleanup_schedule_jobs(factory, tid, [real_schedule, shadow_schedule])
        await cleanup(factory, tid, card_ids=[real_card, shadow_card],
                      schedule_ids=[real_schedule, shadow_schedule],
                      course_ids=[real_course, shadow_course])
