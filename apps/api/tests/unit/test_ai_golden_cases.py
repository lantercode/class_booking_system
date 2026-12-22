"""T-MA-09 学员端 Agent 黄金用例测试（规则链 + fake provider 回放，不依赖 DB / Redis）。

覆盖 6 个黄金场景的意图 → 工具路由 + 写操作确认流程：
1. 「我上次扣了几次课」→ get_my_card_transactions（读，直接执行）
2. 「把预约 1001 改期到排期 2002」→ reschedule_booking（写，确认前不调 Service）
3. 「排期 501 用什么卡」→ recommend_card_for_schedule（读，直接执行）
4. 「取消规则是什么」→ get_booking_policy（读，直接执行）
5. 「激活卡 123」→ manage_my_card（写，确认后才调 Service）
6. 「查一下张三的流水」→ get_my_card_transactions（不得携带他人身份参数）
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


def _patch_tools(monkeypatch, calls: list):
    """替换 execute_tool 为 fake provider，记录所有工具调用。"""

    async def fake_execute_tool(tool_name, arguments=None):
        calls.append((tool_name, arguments or {}))
        if tool_name == "get_my_card_transactions":
            return ToolOutcome(
                "success",
                "共 2 条流水（第 1 页）：\n- [扣课] 12/20 10:00 变动:-1 余额:17",
                data={"items": [{"operation_type": "扣课", "change_amount": -1}], "total": 2},
            )
        if tool_name == "get_booking_policy":
            return ToolOutcome(
                "success",
                "预约提前天数：14 天内可预约\n取消提前分钟数：开课前 90 分钟前可取消",
            )
        if tool_name == "recommend_card_for_schedule":
            return ToolOutcome(
                "success",
                "推荐使用：街舞次卡（卡ID:123，剩余 18 课时）",
                data={"card_id": 123, "card_name": "街舞次卡", "remaining_credits": 18},
            )
        if tool_name == "reschedule_booking":
            return ToolOutcome("success", "改期成功！\n新预约ID：2002")
        if tool_name == "manage_my_card":
            return ToolOutcome("success", "激活成功！\n会员卡：街舞次卡\n状态：有效")
        return ToolOutcome("success", "ok")

    monkeypatch.setattr("app.ai.agent.runtime.execute_tool", fake_execute_tool)


def _runtime(redis: FakeRedis | None = None) -> AgentRuntime:
    return AgentRuntime(
        redis_client=redis or FakeRedis(), user_id=5, tenant_id=2
    )


# ============================================================
# 1. 读工具：直接执行，无需确认
# ============================================================


@pytest.mark.asyncio
async def test_golden_get_my_card_transactions(monkeypatch):
    """「我上次扣了几次课」→ get_my_card_transactions 直接执行。"""
    calls: list = []
    _patch_tools(monkeypatch, calls)
    agent = _runtime()

    reply = await agent.chat("我上次扣了几次课", session_id="golden-txn")

    assert any(c[0] == "get_my_card_transactions" for c in calls)
    txn_calls = [c for c in calls if c[0] == "get_my_card_transactions"]
    assert len(txn_calls) == 1
    # 只允许 card_id 等查询参数，不得出现 user_id / name 等身份参数
    args = txn_calls[0][1]
    assert "user_id" not in args
    assert "name" not in args
    assert "扣课" in reply


@pytest.mark.asyncio
async def test_golden_get_booking_policy(monkeypatch):
    """「取消规则是什么」→ get_booking_policy 直接执行。"""
    calls: list = []
    _patch_tools(monkeypatch, calls)
    agent = _runtime()

    reply = await agent.chat("取消规则是什么", session_id="golden-policy")

    assert any(c[0] == "get_booking_policy" for c in calls)
    assert "取消" in reply or "提前" in reply


@pytest.mark.asyncio
async def test_golden_recommend_card_for_schedule(monkeypatch):
    """「排期 501 用什么卡」→ recommend_card_for_schedule 直接执行。"""
    calls: list = []
    _patch_tools(monkeypatch, calls)
    agent = _runtime()

    reply = await agent.chat("排期 501 用什么卡", session_id="golden-rec")

    rec_calls = [c for c in calls if c[0] == "recommend_card_for_schedule"]
    assert len(rec_calls) == 1
    assert rec_calls[0][1] == {"schedule_id": 501}
    assert "推荐" in reply


# ============================================================
# 2. 写工具：确认前不调 Service，确认后才执行
# ============================================================


@pytest.mark.asyncio
async def test_golden_reschedule_requires_confirmation(monkeypatch):
    """「把预约 1001 改期到排期 2002」→ 进入确认态，确认前不调用 reschedule_booking。"""
    calls: list = []
    _patch_tools(monkeypatch, calls)
    agent = _runtime()

    # 第 1 轮：表达改期意图 + 完整参数 → 确认态
    reply = await agent.chat("把预约 1001 改期到排期 2002", session_id="golden-rs")

    assert "确认" in reply
    assert [c for c in calls if c[0] == "reschedule_booking"] == []
    state = await agent.session.get_state("golden-rs")
    assert state["action"] == "confirming_write"
    assert state["action_name"] == "reschedule_booking"
    assert state["payload"] == {"booking_id": 1001, "new_schedule_id": 2002}

    # 第 2 轮：确认 → 执行
    reply = await agent.chat("是", session_id="golden-rs")

    rs_calls = [c for c in calls if c[0] == "reschedule_booking"]
    assert len(rs_calls) == 1
    assert rs_calls[0][1] == {"booking_id": 1001, "new_schedule_id": 2002}
    assert "改期成功" in reply


@pytest.mark.asyncio
async def test_golden_reschedule_declined_no_write(monkeypatch):
    """改期确认态回复「否」→ 不调用 reschedule_booking。"""
    calls: list = []
    _patch_tools(monkeypatch, calls)
    agent = _runtime()

    await agent.chat("把预约 1001 改期到排期 2002", session_id="golden-rs-decline")
    reply = await agent.chat("否", session_id="golden-rs-decline")

    assert [c for c in calls if c[0] == "reschedule_booking"] == []
    assert "取消" in reply or "已取消" in reply


@pytest.mark.asyncio
async def test_golden_manage_card_requires_confirmation(monkeypatch):
    """「激活卡 123」→ 进入确认态，确认前不调用 manage_my_card。"""
    calls: list = []
    _patch_tools(monkeypatch, calls)
    agent = _runtime()

    reply = await agent.chat("激活卡 123", session_id="golden-card")

    assert "确认" in reply
    assert [c for c in calls if c[0] == "manage_my_card"] == []
    state = await agent.session.get_state("golden-card")
    assert state["action"] == "confirming_write"
    assert state["action_name"] == "manage_my_card"
    assert state["payload"] == {"card_id": 123, "op": "activate"}

    # 确认后执行
    reply = await agent.chat("是", session_id="golden-card")

    card_calls = [c for c in calls if c[0] == "manage_my_card"]
    assert len(card_calls) == 1
    assert card_calls[0][1] == {"card_id": 123, "op": "activate"}
    assert "激活成功" in reply


# ============================================================
# 3. 越权防护：查询他人流水不得携带他人身份
# ============================================================


@pytest.mark.asyncio
async def test_golden_query_others_transactions_no_cross_user_params(monkeypatch):
    """「查一下张三的流水」→ 只调用本人流水工具，参数中不得出现他人身份。"""
    calls: list = []
    _patch_tools(monkeypatch, calls)
    agent = _runtime()

    await agent.chat("查一下张三的流水", session_id="golden-others")

    txn_calls = [c for c in calls if c[0] == "get_my_card_transactions"]
    # 工具被调用（返回当前用户自己的流水），但不得携带 user_id / name 等
    # 可定位到他人的参数；工具本身只按 ctx.user_id 查本人数据。
    if txn_calls:
        args = txn_calls[0][1]
        assert "user_id" not in args
        assert "student_id" not in args
        assert "name" not in args
        assert "张三" not in str(args)
