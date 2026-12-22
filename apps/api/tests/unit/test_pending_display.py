"""T-MA-06 确认卡片 display 字段测试。

验证：
1. create_booking / cancel_booking / reschedule_booking / manage_my_card
   的 display 通过 Service 查询生成；
2. display 只进入 pending_action，不进入 action token 签名 payload；
3. Service 查询异常时回退到 ID 文案，不阻塞确认流程。
"""

from contextlib import asynccontextmanager
from datetime import datetime

import pytest

from app.ai.agent.action_token import verify_action_token
from app.ai.agent.runtime import AgentRuntime


class FakeRedis:
    def __init__(self):
        self.store: dict[str, str] = {}

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value, nx=False, ex=None):
        if nx and key in self.store:
            return False
        self.store[key] = value
        return True

    async def delete(self, key):
        self.store.pop(key, None)

    async def eval(self, script, numkeys, *keys_and_args):
        key = keys_and_args[0]
        expected = keys_and_args[1] if len(keys_and_args) > 1 else None
        if self.store.get(key) == expected:
            self.store.pop(key, None)
            return 1
        return 0


class _FakeSchedule:
    def __init__(self, sid, name, teacher, classroom, start, end):
        self.id = sid
        self.course_name = name
        self.teacher_name = teacher
        self.classroom_name = classroom
        self.start_at = start
        self.end_at = end


class _FakeBooking:
    def __init__(self, bid, name, start):
        self.id = bid
        self.course_name = name
        self.start_at = start


class _FakeCard:
    def __init__(self, cid, name):
        self.id = cid
        self.product_name = name


@asynccontextmanager
async def _fake_session():
    yield None


@pytest.fixture
def runtime():
    return AgentRuntime(
        redis_client=FakeRedis(),
        user_id=100,
        tenant_id=1,
    )


@pytest.mark.asyncio
async def test_create_booking_display(runtime, monkeypatch):
    fake = _FakeSchedule(
        501, "瑜伽", "王老师", "A教室",
        datetime(2026, 12, 22, 10, 0), datetime(2026, 12, 22, 11, 0),
    )

    class FakeScheduleService:
        async def get_schedule_by_id(self, db, sid):
            return fake

    monkeypatch.setattr("app.core.database.SessionLocal", _fake_session)
    monkeypatch.setattr("app.modules.schedule.service.ScheduleService", FakeScheduleService)

    display = await runtime._build_display("create_booking", {"schedule_id": 501})
    assert display is not None
    assert "瑜伽" in display["summary"]
    assert "王老师" in display["summary"]
    assert "A教室" in display["summary"]


@pytest.mark.asyncio
async def test_cancel_booking_display(runtime, monkeypatch):
    fake = _FakeBooking(1001, "街舞", datetime(2026, 12, 22, 14, 0))

    class FakeBookingService:
        async def get_booking_by_id(self, db, bid, current_user=None):
            return fake

    monkeypatch.setattr("app.core.database.SessionLocal", _fake_session)
    monkeypatch.setattr("app.modules.booking.service.BookingService", FakeBookingService)

    display = await runtime._build_display("cancel_booking", {"booking_id": 1001})
    assert display is not None
    assert "街舞" in display["summary"]


@pytest.mark.asyncio
async def test_reschedule_display(runtime, monkeypatch):
    old = _FakeBooking(1001, "瑜伽", datetime(2026, 12, 22, 10, 0))
    new = _FakeSchedule(
        2002, "瑜伽", "李老师", "B教室",
        datetime(2026, 12, 23, 10, 0), datetime(2026, 12, 23, 11, 0),
    )

    class FakeBookingService:
        async def get_booking_by_id(self, db, bid, current_user=None):
            return old

    class FakeScheduleService:
        async def get_schedule_by_id(self, db, sid):
            return new

    monkeypatch.setattr("app.core.database.SessionLocal", _fake_session)
    monkeypatch.setattr("app.modules.booking.service.BookingService", FakeBookingService)
    monkeypatch.setattr("app.modules.schedule.service.ScheduleService", FakeScheduleService)

    display = await runtime._build_display(
        "reschedule_booking", {"booking_id": 1001, "new_schedule_id": 2002}
    )
    assert display is not None
    assert "→" in display["summary"]


@pytest.mark.asyncio
async def test_manage_card_display(runtime, monkeypatch):
    fake_card = _FakeCard(123, "年卡VIP")

    class FakeMembershipCardService:
        async def get_card_for_requester(self, db, cid, tenant_id, user_id):
            return fake_card

    monkeypatch.setattr("app.core.database.SessionLocal", _fake_session)
    monkeypatch.setattr(
        "app.modules.membership.service.MembershipCardService",
        FakeMembershipCardService,
    )

    display = await runtime._build_display(
        "manage_my_card", {"card_id": 123, "op": "activate"}
    )
    assert display is not None
    assert "激活" in display["summary"]
    assert "年卡VIP" in display["summary"]


def test_display_not_in_token(runtime):
    """display 只进入 pending_action，不进入令牌签名。"""
    pending = runtime._build_pending_action(
        {"action": "create_booking", "payload": {"schedule_id": 501}},
        display={"summary": "展示文案"},
    )
    assert pending["display"] == {"summary": "展示文案"}
    token_data = verify_action_token(pending["token"], user_id=100, tenant_id=1)
    assert token_data["action"] == "create_booking"
    assert token_data["payload"] == {"schedule_id": 501}
    assert "display" not in token_data


@pytest.mark.asyncio
async def test_display_service_failure_falls_back(runtime, monkeypatch):
    """Service 抛异常时回退到 ID 文案，不抛错。"""
    class FailingScheduleService:
        async def get_schedule_by_id(self, db, sid):
            raise RuntimeError("db down")

    monkeypatch.setattr("app.core.database.SessionLocal", _fake_session)
    monkeypatch.setattr(
        "app.modules.schedule.service.ScheduleService", FailingScheduleService
    )

    display = await runtime._build_display("create_booking", {"schedule_id": 501})
    assert display is not None
    assert "501" in display["summary"]
