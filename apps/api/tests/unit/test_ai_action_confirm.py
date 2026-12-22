"""P1-5 写操作确认令牌单测（不联网 / 不连 DB / 不连 Redis）。"""

import json
import time

import pytest

from app.ai.agent.action_token import (
    ActionTokenError,
    _b64encode,
    _sign,
    issue_action_token,
    verify_action_token,
)
from app.core.config import get_settings


def _issue(**overrides):
    params = dict(
        action="create_booking",
        payload={"schedule_id": 1},
        user_id=10,
        tenant_id=2,
    )
    params.update(overrides)
    return issue_action_token(**params)


def test_token_roundtrip_returns_payload():
    data = verify_action_token(_issue(), user_id=10, tenant_id=2)

    assert data["action"] == "create_booking"
    assert data["payload"] == {"schedule_id": 1}


def test_tampered_token_is_rejected():
    token = _issue()
    body, signature = token.split(".", 1)

    with pytest.raises(ActionTokenError):
        verify_action_token(f"{body}x.{signature}", user_id=10, tenant_id=2)


def test_identity_mismatch_is_rejected():
    token = _issue()

    with pytest.raises(ActionTokenError):
        verify_action_token(token, user_id=11, tenant_id=2)
    with pytest.raises(ActionTokenError):
        verify_action_token(token, user_id=10, tenant_id=3)


def test_expired_token_is_rejected():
    token = _issue(ttl_seconds=-1)

    with pytest.raises(ActionTokenError):
        verify_action_token(token, user_id=10, tenant_id=2)


def test_malformed_token_is_rejected():
    with pytest.raises(ActionTokenError):
        verify_action_token("not-a-token", user_id=10, tenant_id=2)


# ============================================================
# A-1：确认令牌 jti 作为幂等键
# ============================================================


def test_token_carries_unique_jti():
    """同一动作、同一参数两次签发必须得到不同 jti（确认接口以 jti 为幂等键）。"""
    first = verify_action_token(_issue(), user_id=10, tenant_id=2)
    second = verify_action_token(_issue(), user_id=10, tenant_id=2)

    assert isinstance(first["jti"], str) and len(first["jti"]) == 32
    assert first["jti"] != second["jti"]


def test_token_without_jti_is_rejected():
    """缺少 jti（例如旧实现/伪造体）必须拒绝，否则幂等键会退化为空段。"""
    body = _b64encode(
        json.dumps(
            {
                "action": "create_booking",
                "payload": {"schedule_id": 1},
                "user_id": 10,
                "tenant_id": 2,
                "exp": int(time.time()) + 300,
            },
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8")
    )
    token = f"{body}.{_sign(body, get_settings().JWT_SECRET)}"

    with pytest.raises(ActionTokenError):
        verify_action_token(token, user_id=10, tenant_id=2)


def test_token_with_unsafe_jti_is_rejected():
    """jti 必须为服务端签发的 32 位小写 hex，避免被拼成异常 Redis key。"""
    body = _b64encode(
        json.dumps(
            {
                "jti": "x:1:*",
                "action": "create_booking",
                "payload": {"schedule_id": 1},
                "user_id": 10,
                "tenant_id": 2,
                "exp": int(time.time()) + 300,
            },
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8")
    )
    token = f"{body}.{_sign(body, get_settings().JWT_SECRET)}"

    with pytest.raises(ActionTokenError):
        verify_action_token(token, user_id=10, tenant_id=2)
