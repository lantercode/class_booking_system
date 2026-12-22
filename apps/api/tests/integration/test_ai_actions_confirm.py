"""A-1 / A-2 修复的 HTTP 级与 DB 级回归测试（真实 Uvicorn:8765 + 真实测试库 / Redis）。

覆盖：
A-1（确认接口幂等以 jti 为准）
  1. 成功确认后重放同一令牌 → 不产生第二条业务记录，返回同一回执；
  2. 首次因业务规则失败（排期已满）→ 释放幂等标记，同一令牌可重试成功；
  3. 非本人 / 跨租户令牌 → 400 拒绝。

A-2（规则链写操作显式确认 + 审计）
  4. 未确认（选完排期）时不写库；
  5. 会话内确认后写库，并落一条 audit_logs（tenant_id / user_id / action / 成功状态）。

运行方式：
  TEST_DATABASE_URL=... PYTHONPATH=src .venv/bin/python -m pytest \
    tests/integration/test_ai_actions_confirm.py -q
"""

import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.ai.agent.action_token import issue_action_token
from app.ai.agent.runtime import AgentRuntime
from app.ai.harness.recorder import ToolExecutionRecorder
from app.core.config import get_settings
from app.core.tenant_context import set_tenant_id
from app.modules.booking.models import Booking, BookingSource, BookingStatus
from app.modules.course.models import Course
from app.modules.notification.models import AuditLog
from app.modules.schedule.models import CourseSchedule, ScheduleStatus
from app.modules.tenant.models import Tenant

BASE = "/api/v1"
TENANT_HEADERS = {"x-tenant-slug": "dance-school"}
SUPER_ADMIN = {"phone": "13800000001", "password": "Test@123456"}
SEED_TEACHER = {"phone": "13800138001", "password": "Test@123456"}


def _unique_phone() -> str:
    return f"139{(time.time_ns() // 1000 + uuid4().int) % 100000000:08d}"


async def _login(client: AsyncClient, account: dict) -> str:
    resp = await client.post(f"{BASE}/auth/login", json={"tenant_slug": "dance-school", **account})
    assert resp.status_code == 200, f"登录失败: {resp.text}"
    body = resp.json()
    assert body["code"] == 0, f"登录业务失败: {body}"
    return body["data"]["access_token"]


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}", **TENANT_HEADERS}


async def _get_role_id(client: AsyncClient, token: str, code: str) -> int:
    resp = await client.get(f"{BASE}/roles", headers=_headers(token))
    assert resp.status_code == 200, f"获取角色列表失败: {resp.text}"
    items = resp.json()["data"]["items"]
    return next(r["id"] for r in items if r["code"] == code)


async def _create_user(client: AsyncClient, token: str, role_code: str, username: str) -> dict:
    role_id = await _get_role_id(client, token, role_code)
    payload = {
        "username": username,
        "phone": _unique_phone(),
        "password": "Test@123456",
        "is_active": True,
        "role_ids": [role_id],
    }
    resp = await client.post(f"{BASE}/admin/users", json=payload, headers=_headers(token))
    assert resp.status_code == 201, f"创建用户失败: {resp.text}"
    body = resp.json()
    assert body["code"] == 0, f"创建用户业务失败: {body}"
    return body["data"]


async def _lookup_user_id(client: AsyncClient, token: str, phone: str) -> int:
    resp = await client.get(f"{BASE}/admin/users", params={"keyword": phone}, headers=_headers(token))
    assert resp.status_code == 200
    items = resp.json()["data"]["items"]
    return next(u["id"] for u in items if u["phone"] == phone)


@pytest.fixture
async def confirm_env(client: AsyncClient, live_server):
    """每个用例独立的一套数据：2 学员（A/B）+ 1 课程 + 2 排期（开放 / 容量 1）。

    全部经独立会话直接落库（聚焦确认接口语义），结束时清理业务数据、审计与用户。
    """
    settings = get_settings()
    engine = create_async_engine(
        settings.DATABASE_URL, echo=False, pool_size=3, max_overflow=5, pool_pre_ping=True
    )
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    admin_token = await _login(client, SUPER_ADMIN)
    teacher_id = (
        await client.get(f"{BASE}/admin/users", params={"keyword": SEED_TEACHER["phone"]},
                         headers=_headers(admin_token))
    )
    teacher_items = teacher_id.json()["data"]["items"]
    teacher_user_id = next(u["id"] for u in teacher_items if u["phone"] == SEED_TEACHER["phone"])

    student_a = await _create_user(client, admin_token, "student", "确认测试学员A")
    student_b = await _create_user(client, admin_token, "student", "确认测试学员B")
    a_id = await _lookup_user_id(client, admin_token, student_a["phone"])
    b_id = await _lookup_user_id(client, admin_token, student_b["phone"])

    async with session_factory() as session:
        tenant = (
            await session.execute(select(Tenant).where(Tenant.slug == "dance-school"))
        ).scalar_one()
        tenant_id = tenant.id

    created = {"course_ids": [], "schedule_ids": [], "booking_ids": []}
    # 时间锚点：固定未来日期 + 随机分钟偏移，避免与同库其他用例时间重叠
    base = (datetime.now(UTC) + timedelta(days=3)).replace(second=0, microsecond=0)
    base += timedelta(minutes=int(uuid4().int % 180))

    async with session_factory() as session:
        set_tenant_id(tenant_id)
        course = Course(
            tenant_id=tenant_id,
            name=f"确认测试课程{uuid4().hex[:6]}",
            duration_minutes=60,
        )
        session.add(course)
        await session.flush()
        created["course_ids"].append(course.id)

        open_schedule = CourseSchedule(
            tenant_id=tenant_id,
            course_id=course.id,
            teacher_id=teacher_user_id,
            start_at=base,
            end_at=base + timedelta(hours=1),
            capacity=5,
            status=ScheduleStatus.NORMAL.value,
        )
        full_schedule = CourseSchedule(
            tenant_id=tenant_id,
            course_id=course.id,
            teacher_id=teacher_user_id,
            start_at=base + timedelta(hours=3),
            end_at=base + timedelta(hours=4),
            capacity=1,
            booked_count=1,
            status=ScheduleStatus.NORMAL.value,
        )
        session.add_all([open_schedule, full_schedule])
        await session.flush()
        created["schedule_ids"].extend([open_schedule.id, full_schedule.id])

        # B 占满 full_schedule（容量 1），用于构造"首次执行业务失败"
        filler = Booking(
            tenant_id=tenant_id,
            schedule_id=full_schedule.id,
            student_id=b_id,
            status=BookingStatus.BOOKED.value,
            source=BookingSource.SELF.value,
        )
        session.add(filler)
        await session.flush()
        created["booking_ids"].append(filler.id)
        await session.commit()

    data = {
        "tenant_id": tenant_id,
        "a_id": a_id,
        "b_id": b_id,
        "a_phone": student_a["phone"],
        "b_phone": student_b["phone"],
        "open_schedule_id": open_schedule.id,
        "full_schedule_id": full_schedule.id,
        "filler_booking_id": filler.id,
        "a_token": await _login(client, {"phone": student_a["phone"], "password": "Test@123456"}),
        "b_token": await _login(client, {"phone": student_b["phone"], "password": "Test@123456"}),
    }

    yield data

    async with session_factory() as session:
        set_tenant_id(tenant_id)
        await session.execute(
            delete(Booking).where(Booking.schedule_id.in_(created["schedule_ids"]))
        )
        await session.execute(
            delete(AuditLog).where(
                AuditLog.user_id.in_([a_id, b_id]), AuditLog.action.like("ai.%")
            )
        )
        await session.execute(
            delete(CourseSchedule).where(CourseSchedule.id.in_(created["schedule_ids"]))
        )
        await session.execute(delete(Course).where(Course.id.in_(created["course_ids"])))
        await session.commit()
    await engine.dispose()

    for phone in (student_a["phone"], student_b["phone"]):
        try:
            items = (
                await client.get(
                    f"{BASE}/admin/users", params={"keyword": phone}, headers=_headers(admin_token)
                )
            ).json()["data"]["items"]
            uid = next((u["id"] for u in items if u["phone"] == phone), None)
            if uid:
                await client.delete(f"{BASE}/admin/users/{uid}", headers=_headers(admin_token))
        except Exception:  # pragma: no cover - 清理尽力而为
            pass


async def _confirm(client: AsyncClient, token: str, action_token: str):
    return await client.post(
        f"{BASE}/ai/actions/confirm",
        json={"token": action_token},
        headers=_headers(token),
    )


async def _booking_count(tenant_id: int, schedule_id: int, student_id: int) -> int:
    settings = get_settings()
    engine = create_async_engine(settings.DATABASE_URL, echo=False, pool_size=2, max_overflow=3)
    try:
        async with async_sessionmaker(bind=engine, class_=AsyncSession)() as session:
            set_tenant_id(tenant_id)
            return (
                await session.execute(
                    select(func.count(Booking.id)).where(
                        Booking.schedule_id == schedule_id,
                        Booking.student_id == student_id,
                        Booking.status == BookingStatus.BOOKED.value,
                    )
                )
            ).scalar_one()
    finally:
        await engine.dispose()


# ============================================================
# A-1：确认接口幂等
# ============================================================


@pytest.mark.asyncio
async def test_replay_after_success_does_not_create_second_booking(client: AsyncClient, confirm_env):
    token = issue_action_token(
        action="create_booking",
        payload={"schedule_id": confirm_env["open_schedule_id"]},
        user_id=confirm_env["a_id"],
        tenant_id=confirm_env["tenant_id"],
    )

    first = await _confirm(client, confirm_env["a_token"], token)
    assert first.status_code == 200, first.text
    assert first.json()["code"] == 0
    assert first.json()["data"]["success"] is True
    assert first.json()["data"]["idempotent_replay"] is False

    second = await _confirm(client, confirm_env["a_token"], token)
    assert second.status_code == 200, second.text
    assert second.json()["code"] == 0
    assert second.json()["data"]["idempotent_replay"] is True
    assert second.json()["data"]["reply"] == first.json()["data"]["reply"]

    assert (
        await _booking_count(
            confirm_env["tenant_id"], confirm_env["open_schedule_id"], confirm_env["a_id"]
        )
        == 1
    )


@pytest.mark.asyncio
async def test_business_failure_releases_idempotency_for_retry(client: AsyncClient, confirm_env):
    token = issue_action_token(
        action="create_booking",
        payload={"schedule_id": confirm_env["full_schedule_id"]},
        user_id=confirm_env["a_id"],
        tenant_id=confirm_env["tenant_id"],
    )

    failed = await _confirm(client, confirm_env["a_token"], token)
    assert failed.status_code == 200, failed.text
    assert failed.json()["data"]["success"] is False
    assert "约满" in failed.json()["data"]["reply"]

    # 释放名额（B 取消 + 计数回退），同一令牌必须可以重试成功
    settings = get_settings()
    engine = create_async_engine(settings.DATABASE_URL, echo=False, pool_size=2, max_overflow=3)
    try:
        async with async_sessionmaker(bind=engine, class_=AsyncSession)() as session:
            set_tenant_id(confirm_env["tenant_id"])
            filler = (
                await session.execute(
                    select(Booking).where(Booking.id == confirm_env["filler_booking_id"])
                )
            ).scalar_one()
            filler.status = BookingStatus.CANCELLED.value
            schedule = (
                await session.execute(
                    select(CourseSchedule).where(
                        CourseSchedule.id == confirm_env["full_schedule_id"]
                    )
                )
            ).scalar_one()
            schedule.booked_count = 0
            await session.commit()
    finally:
        await engine.dispose()

    retried = await _confirm(client, confirm_env["a_token"], token)
    assert retried.status_code == 200, retried.text
    assert retried.json()["data"]["success"] is True, retried.text
    assert retried.json()["data"]["idempotent_replay"] is False

    assert (
        await _booking_count(
            confirm_env["tenant_id"], confirm_env["full_schedule_id"], confirm_env["a_id"]
        )
        == 1
    )


@pytest.mark.asyncio
async def test_token_of_other_user_is_rejected(client: AsyncClient, confirm_env):
    token = issue_action_token(
        action="create_booking",
        payload={"schedule_id": confirm_env["open_schedule_id"]},
        user_id=confirm_env["b_id"],
        tenant_id=confirm_env["tenant_id"],
    )

    resp = await _confirm(client, confirm_env["a_token"], token)

    assert resp.status_code == 400, resp.text
    assert "身份" in resp.json()["msg"]
    assert (
        await _booking_count(
            confirm_env["tenant_id"], confirm_env["open_schedule_id"], confirm_env["b_id"]
        )
        == 0
    )


@pytest.mark.asyncio
async def test_cross_tenant_token_is_rejected(client: AsyncClient, confirm_env):
    token = issue_action_token(
        action="create_booking",
        payload={"schedule_id": confirm_env["open_schedule_id"]},
        user_id=confirm_env["a_id"],
        tenant_id=confirm_env["tenant_id"] + 999,
    )

    resp = await _confirm(client, confirm_env["a_token"], token)

    assert resp.status_code == 400, resp.text
    assert "身份" in resp.json()["msg"]


# ============================================================
# A-2：规则链显式确认 + 写操作审计（DB 级）
# ============================================================


@pytest.mark.asyncio
async def test_rule_chain_requires_confirmation_and_audits_writes(confirm_env):
    settings = get_settings()
    engine = create_async_engine(
        settings.DATABASE_URL, echo=False, pool_size=3, max_overflow=5, pool_pre_ping=True
    )
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    redis_client = Redis.from_url(settings.REDIS_URL, decode_responses=True)
    session_id = f"rule-confirm-{uuid4().hex[:8]}"

    runtime = AgentRuntime(
        redis_client=redis_client,
        user_id=confirm_env["a_id"],
        tenant_id=confirm_env["tenant_id"],
        recorder=ToolExecutionRecorder(enabled=True),
    )

    try:
        # 第 1 轮：表达预约意图 → 只给排期选项，不写库
        options = await runtime.chat("帮我预约", session_id=session_id)
        assert "请回复数字" in options, options

        state = await runtime.session.get_state(session_id)
        schedules = state.get("schedules") or []
        index = next(
            i for i, item in enumerate(schedules)
            if item["id"] == confirm_env["open_schedule_id"]
        )

        # 第 2 轮：选择排期 → 进入确认态 + 确认令牌，仍不写库
        prompt = await runtime.chat(str(index + 1), session_id=session_id)
        assert "请回复" in prompt, prompt
        assert runtime.pending_action is not None
        assert runtime.pending_action["action"] == "create_booking"
        assert runtime.pending_action["token"]

        state = await runtime.session.get_state(session_id)
        assert state["action"] == "confirming_write"
        assert state["payload"] == {"schedule_id": confirm_env["open_schedule_id"]}
        assert (
            await _booking_count(
                confirm_env["tenant_id"], confirm_env["open_schedule_id"], confirm_env["a_id"]
            )
            == 0
        ), "未确认前不得写库"

        # 第 3 轮：明确确认 → 写库 + 落审计
        reply = await runtime.chat("确认", session_id=session_id)
        assert "预约成功" in reply, reply
        assert await runtime.session.get_state(session_id) == {}

        assert (
            await _booking_count(
                confirm_env["tenant_id"], confirm_env["open_schedule_id"], confirm_env["a_id"]
            )
            == 1
        )

        async with session_factory() as session:
            set_tenant_id(confirm_env["tenant_id"])
            audit = (
                await session.execute(
                    select(AuditLog).where(
                        AuditLog.tenant_id == confirm_env["tenant_id"],
                        AuditLog.user_id == confirm_env["a_id"],
                        AuditLog.action == "ai.create_booking",
                    )
                )
            ).scalars().all()

        assert len(audit) == 1
        payload = audit[0].payload or {}
        assert payload.get("success") is True
        assert payload.get("result_kind") == "success"
        assert payload.get("confirmation_source") == "session_confirm"
        assert payload.get("params") == {"schedule_id": confirm_env["open_schedule_id"]}
    finally:
        await redis_client.delete(runtime.session._state_scope_key(session_id))
        await redis_client.delete(runtime.session._session_scope_key(session_id))
        await redis_client.close()
        await engine.dispose()
