"""T-MA-07 结构化 blocks 响应测试。

验证规则链在以下意图下附带 blocks（从工具 outcome.data 构造，不二次查库）：
- schedule_list (query_schedules / get_schedule_detail)
- booking_list (get_my_bookings)
- card_list (get_my_cards)
- card_recommendation (recommend_card_for_schedule)
- transaction_list (get_my_card_transactions)

以及 ChatResponse 中 blocks 为可选、缺省不出现。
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


def _make_calls(calls):
    async def fake_execute_tool(name, args, user_id, tenant_id):
        calls.append((name, args))
        return calls[0][1] if False else ToolOutcome("success", "文本结果")
    return fake_execute_tool


@pytest.mark.asyncio
async def test_query_schedules_emits_schedule_list_block(runtime, monkeypatch):
    data = {
        "schedules": [
            {
                "id": 501, "course_name": "瑜伽", "date": "2026-12-22",
                "time": "10:00-11:00", "teacher": "王老师",
                "remaining": 5, "capacity": 20,
            }
        ]
    }

    async def fake_tool(name, args, uid, tid):
        return ToolOutcome("success", "排期如下", data=data)

    monkeypatch.setattr(runtime, "_call_tool", fake_tool)

    await runtime.chat(user_input="明天有什么课", session_id="s1")
    assert runtime.blocks is not None
    block = runtime.blocks[0]
    assert block["type"] == "schedule_list"
    item = block["items"][0]
    assert item["schedule_id"] == 501
    assert item["course_name"] == "瑜伽"
    assert item["remaining"] == 5
    assert item["capacity"] == 20


@pytest.mark.asyncio
async def test_get_my_bookings_emits_booking_list_block(runtime, monkeypatch):
    data = {
        "items": [
            {
                "booking_id": 1001, "course_name": "街舞",
                "start_at": "2026-12-22T14:00:00", "status": "已预约",
            }
        ]
    }

    async def fake_tool(name, args, uid, tid):
        return ToolOutcome("success", "预约记录", data=data)

    monkeypatch.setattr(runtime, "_call_tool", fake_tool)

    await runtime.chat(user_input="我的预约", session_id="s2")
    block = runtime.blocks[0]
    assert block["type"] == "booking_list"
    assert block["items"][0]["booking_id"] == 1001
    assert block["items"][0]["course_name"] == "街舞"


@pytest.mark.asyncio
async def test_get_my_cards_emits_card_list_block(runtime, monkeypatch):
    data = {
        "items": [
            {
                "card_id": 123, "card_name": "年卡",
                "remaining_credits": None, "expire_at": "2027-12-31",
            }
        ]
    }

    async def fake_tool(name, args, uid, tid):
        return ToolOutcome("success", "会员卡", data=data)

    monkeypatch.setattr(runtime, "_call_tool", fake_tool)

    await runtime.chat(user_input="我的会员卡", session_id="s3")
    block = runtime.blocks[0]
    assert block["type"] == "card_list"
    assert block["items"][0]["card_id"] == 123
    assert block["items"][0]["remaining_credits"] is None


@pytest.mark.asyncio
async def test_get_my_card_transactions_emits_transaction_block(runtime, monkeypatch):
    data = {
        "items": [
            {
                "time": "12/22 10:00", "operation_type": "扣课",
                "change_amount": -1, "balance_after": 9, "card_name": "次卡",
            }
        ]
    }

    async def fake_tool(name, args, uid, tid):
        return ToolOutcome("success", "流水", data=data)

    monkeypatch.setattr(runtime, "_call_tool", fake_tool)

    await runtime.chat(user_input="我的课时流水", session_id="s4")
    block = runtime.blocks[0]
    assert block["type"] == "transaction_list"
    assert block["items"][0]["operation_type"] == "扣课"
    assert block["items"][0]["change_amount"] == -1


@pytest.mark.asyncio
async def test_recommend_card_emits_card_recommendation_block(runtime, monkeypatch):
    data = {
        "card_id": 123, "card_name": "次卡",
        "remaining_credits": 9, "expire_at": "2027-12-31",
        "available_reason": "该卡可用于此排期",
    }

    async def fake_tool(name, args, uid, tid):
        return ToolOutcome("success", "推荐卡", data=data)

    monkeypatch.setattr(runtime, "_call_tool", fake_tool)

    await runtime.chat(user_input="排期 501 用什么卡", session_id="s5")
    block = runtime.blocks[0]
    assert block["type"] == "card_recommendation"
    assert block["card_id"] == 123
    assert block["available_reason"] == "该卡可用于此排期"


@pytest.mark.asyncio
async def test_blocks_reset_each_request(runtime, monkeypatch):
    """上一轮的 blocks 不应残留到下一轮（无 blocks 的请求不返回 blocks）。"""
    data_with = {"schedules": [{"id": 1, "course_name": "x", "date": "", "time": "", "teacher": "", "remaining": 1, "capacity": 1}]}

    async def fake_with(name, args, uid, tid):
        return ToolOutcome("success", "ok", data=data_with)

    async def fake_without(name, args, uid, tid):
        return ToolOutcome("success", "余额 10", data=None)

    monkeypatch.setattr(runtime, "_call_tool", fake_with)
    await runtime.chat(user_input="明天有什么课", session_id="s6")
    assert runtime.blocks is not None

    monkeypatch.setattr(runtime, "_call_tool", fake_without)
    await runtime.chat(user_input="余额", session_id="s6")
    assert runtime.blocks is None


@pytest.mark.asyncio
async def test_get_schedule_detail_emits_schedule_list_block(runtime, monkeypatch):
    data = {
        "schedule_id": 501, "course_name": "瑜伽",
        "start_at": "2026-12-22 10:00", "end_at": "11:00",
        "teacher_name": "王老师", "remaining": 5, "capacity": 20,
    }

    async def fake_tool(name, args, uid, tid):
        return ToolOutcome("success", "详情", data=data)

    monkeypatch.setattr(runtime, "_call_tool", fake_tool)

    await runtime.chat(user_input="排期 501 的详情", session_id="s7")
    block = runtime.blocks[0]
    assert block["type"] == "schedule_list"
    assert block["items"][0]["schedule_id"] == 501
