"""T-MA-05 / T-MA-06 多轮写操作测试：改期预约、管理会员卡。

通过 monkeypatch execute_tool 模拟 Service 层，验证：
1. reschedule_booking 参数缺失时进入 collecting 多轮；
2. collecting 状态下补充参数后进入 confirming_write；
3. confirming_write 确认后调用工具，返回成功；
4. pending_action 包含 display 字段（不进入令牌 payload）。
"""

import pytest

from app.ai.agent.runtime import AgentRuntime
from app.ai.mcp_server import ToolOutcome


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


@pytest.fixture
def runtime(monkeypatch):
    rt = AgentRuntime(
        redis_client=FakeRedis(),
        user_id=100,
        tenant_id=1,
    )
    return rt


@pytest.mark.asyncio
async def test_reschedule_requires_new_schedule_id_then_confirms(runtime, monkeypatch):
    session_id = "sess-reschedule"
    calls = []

    async def fake_execute_tool(trace, step, tool_name, arguments):
        calls.append((tool_name, arguments))
        if tool_name == "reschedule_booking":
            return ToolOutcome("success", "改期成功")
        return ToolOutcome("success", "ok")

    monkeypatch.setattr(runtime, "_call_tool", fake_execute_tool)
    # display 查询失败时回退到 ID 文案，不阻塞；用 async lambda 模拟
    async def _fake_display(action, payload):
        return None
    monkeypatch.setattr(runtime, "_build_display", _fake_display)

    # 第一轮：只给 booking_id，缺 new_schedule_id
    reply = await runtime.chat(user_input="改期 1001", session_id=session_id)
    assert "目标排期 ID" in reply
    assert runtime.pending_action is None
    state = await runtime.session.get_state(session_id)
    assert state["action"] == "collecting_reschedule"
    assert state["booking_id"] == 1001

    # 第二轮：补充 new_schedule_id → 进入确认
    reply = await runtime.chat(user_input="2002", session_id=session_id)
    assert "确认改期" in reply
    assert runtime.pending_action is not None
    assert runtime.pending_action["action"] == "reschedule_booking"
    assert runtime.pending_action["payload"] == {
        "booking_id": 1001,
        "new_schedule_id": 2002,
    }
    state = await runtime.session.get_state(session_id)
    assert state["action"] == "confirming_write"
    assert state["action_name"] == "reschedule_booking"

    # 第三轮：确认 → 调用工具
    reply = await runtime.chat(user_input="是", session_id=session_id)
    assert "改期成功" in reply
    assert calls and calls[-1][0] == "reschedule_booking"
    assert calls[-1][1] == {"booking_id": 1001, "new_schedule_id": 2002}


@pytest.mark.asyncio
async def test_reschedule_full_params_in_one_turn(runtime, monkeypatch):
    session_id = "sess-reschedule-full"
    calls = []

    async def fake_execute_tool(trace, step, tool_name, arguments):
        calls.append((tool_name, arguments))
        return ToolOutcome("success", "改期成功")

    monkeypatch.setattr(runtime, "_call_tool", fake_execute_tool)

    async def _fake_display(action, payload):
        return None
    monkeypatch.setattr(runtime, "_build_display", _fake_display)

    reply = await runtime.chat(
        user_input="把预约 1001 改期到排期 2002", session_id=session_id
    )
    assert "确认改期" in reply
    assert runtime.pending_action["payload"] == {
        "booking_id": 1001,
        "new_schedule_id": 2002,
    }

    reply = await runtime.chat(user_input="是", session_id=session_id)
    assert "改期成功" in reply


@pytest.mark.asyncio
async def test_manage_card_requires_card_id_then_confirms(runtime, monkeypatch):
    session_id = "sess-manage-card"
    calls = []

    async def fake_execute_tool(trace, step, tool_name, arguments):
        calls.append((tool_name, arguments))
        return ToolOutcome("success", "操作成功")

    monkeypatch.setattr(runtime, "_call_tool", fake_execute_tool)

    async def _fake_display(action, payload):
        return None
    monkeypatch.setattr(runtime, "_build_display", _fake_display)

    # 第一轮：只给 op，缺 card_id
    reply = await runtime.chat(user_input="激活卡", session_id=session_id)
    assert "会员卡 ID" in reply
    state = await runtime.session.get_state(session_id)
    assert state["action"] == "collecting_manage_card"
    assert state["op"] == "activate"

    # 第二轮：补充 card_id → 确认
    reply = await runtime.chat(user_input="123", session_id=session_id)
    assert "激活" in reply and "确认" in reply
    assert runtime.pending_action["action"] == "manage_my_card"
    assert runtime.pending_action["payload"] == {"card_id": 123, "op": "activate"}

    # 第三轮：确认
    reply = await runtime.chat(user_input="是", session_id=session_id)
    assert "操作成功" in reply
    assert calls[-1][0] == "manage_my_card"
    assert calls[-1][1] == {"card_id": 123, "op": "activate"}


@pytest.mark.asyncio
async def test_manage_card_unfreeze_full_params(runtime, monkeypatch):
    session_id = "sess-unfreeze"
    calls = []

    async def fake_execute_tool(trace, step, tool_name, arguments):
        calls.append((tool_name, arguments))
        return ToolOutcome("success", "解冻成功")

    monkeypatch.setattr(runtime, "_call_tool", fake_execute_tool)

    async def _fake_display(action, payload):
        return None
    monkeypatch.setattr(runtime, "_build_display", _fake_display)

    reply = await runtime.chat(user_input="解冻卡 456", session_id=session_id)
    assert "确认" in reply
    assert runtime.pending_action["payload"] == {"card_id": 456, "op": "unfreeze"}

    reply = await runtime.chat(user_input="是", session_id=session_id)
    assert "解冻成功" in reply


@pytest.mark.asyncio
async def test_confirming_write_rejects_invalid_action(runtime, monkeypatch):
    """写入确认白名单不包含的 action_name 不应执行。"""
    session_id = "sess-invalid"
    await runtime.session.set_state(
        session_id,
        {"action": "confirming_write", "action_name": "delete_all", "payload": {}},
    )

    called = {"flag": False}

    async def fake_execute_tool(trace, step, tool_name, arguments):
        called["flag"] = True
        return ToolOutcome("success", "should not happen")

    monkeypatch.setattr(runtime, "_call_tool", fake_execute_tool)

    reply = await runtime.chat(user_input="是", session_id=session_id)
    assert not called["flag"]
    assert "重新开始" in reply
