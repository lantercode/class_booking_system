"""A-5 / A-6 / A-7 回归：会话锁唯一令牌、提示词与密钥、确认态续接历史。

不依赖真实 DB / Redis / 网络。
"""

from types import SimpleNamespace

import pytest

from app.ai.agent import action_token
from app.ai.agent.action_token import issue_action_token, verify_action_token
from app.ai.agent.prompts import (
    SYSTEM_PROMPT,
    build_llm_messages,
    build_llm_safety_suffix,
    build_system_prompt,
)
from app.ai.agent.runtime import AgentRuntime
from app.ai.mcp_server import ToolOutcome


class FakeRedis:
    """内存版 Redis：支持 get/set(nx,ex)/delete/eval，用于锁语义验证。"""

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


# ============================================================
# A-5 会话锁：唯一令牌 + compare-and-delete
# ============================================================


@pytest.mark.asyncio
async def test_lock_value_is_unique_token_not_fixed_string():
    redis = FakeRedis()
    runtime = AgentRuntime(redis_client=redis, user_id=1, tenant_id=1)

    token = await runtime._acquire_lock("ai:lock:user_1:s1")

    assert isinstance(token, str) and token
    assert token != "1"
    assert redis.store["ai:lock:user_1:s1"] == token


@pytest.mark.asyncio
async def test_release_does_not_delete_other_workers_lock():
    """A 持锁超时后 B 持锁，A 释放不得删除 B 的锁。"""
    redis = FakeRedis()
    a = AgentRuntime(redis_client=redis, user_id=1, tenant_id=1)
    b = AgentRuntime(redis_client=redis, user_id=1, tenant_id=1)

    token_a = await a._acquire_lock("ai:lock:user_1:s1", ttl=1)
    assert token_a is not None
    # B 在 A 的锁超时（TTL 到期被 Redis 清理）后抢到锁
    redis.store.pop("ai:lock:user_1:s1")
    token_b = await b._acquire_lock("ai:lock:user_1:s1")
    assert token_b is not None and token_b != token_a

    await a._release_lock("ai:lock:user_1:s1", token_a)

    assert redis.store["ai:lock:user_1:s1"] == token_b

    # B 自己释放才会真正删除
    await b._release_lock("ai:lock:user_1:s1", token_b)
    assert "ai:lock:user_1:s1" not in redis.store


@pytest.mark.asyncio
async def test_second_worker_is_rejected_while_lock_held():
    redis = FakeRedis()
    a = AgentRuntime(redis_client=redis, user_id=1, tenant_id=1)
    b = AgentRuntime(redis_client=redis, user_id=1, tenant_id=1)

    assert await a._acquire_lock("ai:lock:user_1:s1") is not None
    assert await b._acquire_lock("ai:lock:user_1:s1") is None

    reply = await b.chat("你好", session_id="s1")

    assert "正在处理" in reply


@pytest.mark.asyncio
async def test_release_with_none_token_is_noop():
    redis = FakeRedis()
    runtime = AgentRuntime(redis_client=redis, user_id=1, tenant_id=1)
    await runtime._acquire_lock("ai:lock:user_1:s1")

    await runtime._release_lock("ai:lock:user_1:s1", None)

    assert "ai:lock:user_1:s1" in redis.store


# ============================================================
# A-6 提示词随写工具开关切换 + action token 独立密钥
# ============================================================


def test_readonly_prompt_keeps_page_entry_wording():
    prompt = build_system_prompt(write_tools_enabled=False)

    assert prompt == SYSTEM_PROMPT
    assert "不由你代操作" in prompt
    assert "由你调用写工具执行" not in prompt
    assert "第一阶段只允许查询类操作" in build_llm_safety_suffix(write_tools_enabled=False)


def test_write_mode_prompt_is_consistent():
    prompt = build_system_prompt(write_tools_enabled=True)

    assert "不由你代操作" not in prompt
    assert "在用户明确回复确认后由你调用写工具执行" in prompt
    # 仍保留"写操作必须先获得用户明确确认"的总口径，不产生矛盾
    assert "写操作必须先获得用户明确确认" in prompt
    assert "第一阶段只允许查询类操作" not in build_llm_safety_suffix(
        write_tools_enabled=True
    )
    assert "用户明确确认后调用一次" in build_llm_safety_suffix(write_tools_enabled=True)


@pytest.mark.parametrize("write_tools_enabled", [False, True])
def test_llm_messages_follow_switch(write_tools_enabled):
    messages = build_llm_messages(
        user_input="帮我约课",
        history=[],
        write_tools_enabled=write_tools_enabled,
    )

    system_text = messages[0]["content"]
    if write_tools_enabled:
        assert "由你调用写工具执行" in system_text
        assert "不由你代操作" not in system_text
    else:
        assert "不由你代操作" in system_text
        assert "由你调用写工具执行" not in system_text


def _settings(**overrides):
    values = {"JWT_SECRET": "jwt-secret", "ACTION_TOKEN_SECRET": "action-secret"}
    values.update(overrides)
    return SimpleNamespace(**values)


def test_action_token_uses_dedicated_secret(monkeypatch):
    monkeypatch.setattr(action_token, "get_settings", lambda: _settings())

    token = issue_action_token(
        action="create_booking",
        payload={"schedule_id": 1},
        user_id=10,
        tenant_id=2,
    )
    data = verify_action_token(token, user_id=10, tenant_id=2)
    assert data["payload"] == {"schedule_id": 1}

    # 用 JWT_SECRET 签发 / 校验的令牌必须失效（证明未复用 JWT_SECRET）
    monkeypatch.setattr(
        action_token, "get_settings", lambda: _settings(ACTION_TOKEN_SECRET="")
    )
    with pytest.raises(action_token.ActionTokenError):
        verify_action_token(token, user_id=10, tenant_id=2)


def test_action_token_falls_back_to_jwt_secret_with_warning(monkeypatch, caplog):
    monkeypatch.setattr(action_token, "_SECRET_FALLBACK_WARNED", False)
    monkeypatch.setattr(
        action_token, "get_settings", lambda: _settings(ACTION_TOKEN_SECRET="")
    )

    with caplog.at_level("WARNING", logger="app.ai.agent.action_token"):
        token = issue_action_token(
            action="cancel_booking",
            payload={"booking_id": 5},
            user_id=1,
            tenant_id=1,
        )

    assert "ACTION_TOKEN_SECRET 未配置" in caplog.text
    assert verify_action_token(token, user_id=1, tenant_id=1)["action"] == "cancel_booking"


# ============================================================
# A-7 确认态续接回合写历史
# ============================================================


@pytest.mark.asyncio
async def test_pending_state_turns_write_full_history(monkeypatch):
    """确认态续接两轮后，历史条数与角色顺序完整（user/assistant 交替）。"""
    schedules = [
        {
            "id": 42,
            "date": "2026-12-25",
            "time": "10:00-11:00",
            "teacher": "张老师",
            "remaining": 3,
            "course_name": "瑜伽",
        }
    ]

    async def fake_execute_tool(tool_name, arguments=None):
        if tool_name == "query_schedules":
            return ToolOutcome("success", "排期列表", data={"schedules": schedules})
        if tool_name == "create_booking":
            return ToolOutcome("success", "预约成功！课程：瑜伽\n预约ID：101")
        return ToolOutcome("success", "ok")

    monkeypatch.setattr("app.ai.agent.runtime.execute_tool", fake_execute_tool)

    redis = FakeRedis()
    agent = AgentRuntime(redis_client=redis, user_id=5, tenant_id=2, recorder=RecordingRecorder())

    first = await agent.chat("帮我预约瑜伽课", session_id="flow")
    assert "请回复数字" in first

    second = await agent.chat("1", session_id="flow")
    assert "确认" in second

    third = await agent.chat("确认", session_id="flow")
    assert "预约成功" in third

    history = await agent.session.get_history("flow")
    assert [item["role"] for item in history] == [
        "user",
        "assistant",
        "user",
        "assistant",
        "user",
        "assistant",
    ]
    assert history[2]["content"] == "1"
    assert history[4]["content"] == "确认"
    # 续接回合的助手回复也必须入库
    assert "确认" in history[3]["content"]
    assert "预约成功" in history[5]["content"]


@pytest.mark.asyncio
async def test_pending_state_empty_input_does_not_pollute_history(monkeypatch):
    redis = FakeRedis()
    agent = AgentRuntime(redis_client=redis, user_id=5, tenant_id=2)
    await agent.session.set_state("flow", {"action": "confirming_cancel", "booking_id": 1})

    reply = await agent.chat("   ", session_id="flow")

    assert "有什么可以帮您" in reply
    assert await agent.session.get_history("flow") == []
