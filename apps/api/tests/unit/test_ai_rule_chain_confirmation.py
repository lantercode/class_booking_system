"""A-2 规则链写操作显式确认 + 审计（不依赖真实 DB / Redis / 网络）.

覆盖：
1. 规则链预约必须先进入确认态，未确认不调用 create_booking（不写库）；
2. 会话内确认后才执行写操作，并通过现有记录器落写操作审计（tenant/user/action/status）；
3. 取消预约的两阶段确认行为不回归；
4. 业务失败时审计状态为 business_error，且确认态被清除。
"""

import pytest

from app.ai.agent.runtime import AgentRuntime
from app.ai.mcp_server import ToolOutcome


class FakeRedis:
    """内存版 Redis，仅支撑 SessionManager 需要的 get/set/delete/eval。"""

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


class RecordingRecorder:
    """Tool 执行记录器替身：只记录调用，不落库（验证 Runtime 的审计接入点）。"""

    def __init__(self):
        self.executions: list[dict] = []
        self.audits: list[dict] = []

    async def start_or_reuse(self, *, tenant_id, user_id, session_id, tool_name, arguments):
        self.executions.append({"tool_name": tool_name, "arguments": arguments})
        return None, None

    async def finish(self, **kwargs):
        return None

    async def record_write_audit(self, **kwargs):
        self.audits.append(kwargs)


SCHEDULES = [
    {
        "id": 42,
        "date": "2026-12-25",
        "time": "10:00-11:00",
        "teacher": "张老师",
        "remaining": 3,
        "course_name": "瑜伽",
    }
]


def _patch_tools(monkeypatch, calls: list[tuple[str, dict]], *, booking_outcome=None):
    async def fake_execute_tool(tool_name, arguments=None):
        calls.append((tool_name, arguments or {}))
        if tool_name == "query_schedules":
            return ToolOutcome("success", "排期列表", data={"schedules": SCHEDULES})
        if tool_name == "create_booking":
            if booking_outcome is not None:
                return booking_outcome
            return ToolOutcome("success", "预约成功！课程：瑜伽\n预约ID：101")
        if tool_name == "cancel_booking":
            return ToolOutcome("success", "取消成功！预约ID：1001")
        return ToolOutcome("success", "ok")

    monkeypatch.setattr("app.ai.agent.runtime.execute_tool", fake_execute_tool)


def _runtime(recorder: RecordingRecorder, session_id: str = "confirm-flow") -> AgentRuntime:
    return AgentRuntime(
        redis_client=FakeRedis(), user_id=5, tenant_id=2, recorder=recorder
    )


@pytest.mark.asyncio
async def test_selecting_schedule_does_not_write_before_confirmation(monkeypatch):
    calls: list[tuple[str, dict]] = []
    _patch_tools(monkeypatch, calls)
    recorder = RecordingRecorder()
    agent = _runtime(recorder)

    options = await agent.chat("帮我预约瑜伽课", session_id="confirm-flow")
    assert "请回复数字" in options
    assert [c for c in calls if c[0] == "create_booking"] == []

    prompt = await agent.chat("1", session_id="confirm-flow")
    assert "请回复" in prompt and "确认" in prompt
    assert [c for c in calls if c[0] == "create_booking"] == []

    state = await agent.session.get_state("confirm-flow")
    assert state["action"] == "confirming_write"
    assert state["action_name"] == "create_booking"
    assert state["payload"] == {"schedule_id": 42}

    # 确认卡片令牌由服务端签发，前端可走 /ai/actions/confirm
    assert agent.pending_action is not None
    assert agent.pending_action["action"] == "create_booking"
    assert agent.pending_action["token"]
    assert recorder.audits == []


@pytest.mark.asyncio
async def test_confirmation_executes_write_and_records_audit(monkeypatch):
    calls: list[tuple[str, dict]] = []
    _patch_tools(monkeypatch, calls)
    recorder = RecordingRecorder()
    agent = _runtime(recorder)

    await agent.chat("帮我预约瑜伽课", session_id="confirm-flow")
    await agent.chat("1", session_id="confirm-flow")

    reply = await agent.chat("确认", session_id="confirm-flow")

    assert "预约成功" in reply
    assert [c for c in calls if c[0] == "create_booking"] == [
        ("create_booking", {"schedule_id": 42})
    ]
    assert await agent.session.get_state("confirm-flow") == {}

    assert len(recorder.audits) == 1
    audit = recorder.audits[0]
    assert audit["tenant_id"] == 2
    assert audit["user_id"] == 5
    assert audit["tool_name"] == "create_booking"
    assert audit["status"] == "success"
    assert audit["confirmation_source"] == "session_confirm"
    assert audit["arguments"] == {"schedule_id": 42}


@pytest.mark.asyncio
async def test_declining_confirmation_does_not_write(monkeypatch):
    calls: list[tuple[str, dict]] = []
    _patch_tools(monkeypatch, calls)
    recorder = RecordingRecorder()
    agent = _runtime(recorder)

    await agent.chat("帮我预约瑜伽课", session_id="confirm-flow")
    await agent.chat("1", session_id="confirm-flow")

    reply = await agent.chat("否", session_id="confirm-flow")

    assert "已取消操作" in reply
    assert [c for c in calls if c[0] == "create_booking"] == []
    assert await agent.session.get_state("confirm-flow") == {}
    assert recorder.audits == []


@pytest.mark.asyncio
async def test_failed_write_is_audited_and_state_cleared(monkeypatch):
    calls: list[tuple[str, dict]] = []
    _patch_tools(
        monkeypatch,
        calls,
        booking_outcome=ToolOutcome(
            "business_error", "该排期已约满", code=400, error_type="BusinessException"
        ),
    )
    recorder = RecordingRecorder()
    agent = _runtime(recorder)

    await agent.chat("帮我预约瑜伽课", session_id="confirm-flow")
    await agent.chat("1", session_id="confirm-flow")

    reply = await agent.chat("是", session_id="confirm-flow")

    assert "约满" in reply
    assert await agent.session.get_state("confirm-flow") == {}
    assert len(recorder.audits) == 1
    assert recorder.audits[0]["status"] == "business_error"
    assert recorder.audits[0]["error_type"] == "BusinessException"


@pytest.mark.asyncio
async def test_cancel_booking_confirmation_regression(monkeypatch):
    """取消预约的两阶段确认不回归：首轮只确认，确认后才写。"""
    calls: list[tuple[str, dict]] = []
    _patch_tools(monkeypatch, calls)
    recorder = RecordingRecorder()
    agent = _runtime(recorder)

    prompt = await agent.chat("取消预约 1001", session_id="cancel-flow")
    assert "您确定要取消预约" in prompt
    assert [c for c in calls if c[0] == "cancel_booking"] == []
    state = await agent.session.get_state("cancel-flow")
    assert state["action"] == "confirming_cancel"
    assert agent.pending_action is not None
    assert agent.pending_action["action"] == "cancel_booking"

    reply = await agent.chat("是", session_id="cancel-flow")
    assert "已成功取消预约" in reply
    assert [c for c in calls if c[0] == "cancel_booking"] == [
        ("cancel_booking", {"booking_id": 1001})
    ]
    assert recorder.audits[-1]["tool_name"] == "cancel_booking"
    assert recorder.audits[-1]["status"] == "success"
