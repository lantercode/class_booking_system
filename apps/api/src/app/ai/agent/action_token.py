"""AI 写操作确认令牌（无状态、防篡改、短时效）。

令牌只承载「拟执行」内容，不承载任何业务判断；确认接口校验令牌后
再通过 ``execute_tool`` → Service 走真实业务链路。

令牌内的 ``jti`` 由服务端签发，确认接口以它作为幂等键（一个令牌 = 一次确认），
因此 jti 必须唯一且不可被调用方指定。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import re
import time
import uuid
from typing import Any

from app.core.config import get_settings

logger = logging.getLogger(__name__)

DEFAULT_TTL_SECONDS = 300

# jti 由服务端签发（uuid4().hex），同时作为确认接口幂等键的一段：
# 必须严格校验字符集，避免被拼接成异常 Redis key。
_JTI_PATTERN = re.compile(r"[0-9a-f]{32}")

_SECRET_FALLBACK_WARNED = False


def _action_token_secret() -> str:
    """签发 / 校验共用的密钥（两侧必须一致）。

    优先使用 ``ACTION_TOKEN_SECRET``，未配置时回退 ``JWT_SECRET`` 并 warning：
    与登录令牌共用密钥会放大泄露面，生产应单独配置。
    """
    global _SECRET_FALLBACK_WARNED

    settings = get_settings()
    secret = (getattr(settings, "ACTION_TOKEN_SECRET", "") or "").strip()
    if secret:
        return secret
    if not _SECRET_FALLBACK_WARNED:
        _SECRET_FALLBACK_WARNED = True
        logger.warning(
            "[ACTION_TOKEN] ACTION_TOKEN_SECRET 未配置，回退 JWT_SECRET；"
            "生产环境请单独配置确认令牌密钥"
        )
    return settings.JWT_SECRET



class ActionTokenError(Exception):
    """令牌无效 / 过期 / 身份不匹配。"""


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def _sign(body: str, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).hexdigest()


def issue_action_token(
    *,
    action: str,
    payload: dict[str, Any],
    user_id: int,
    tenant_id: int,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
) -> str:
    secret = _action_token_secret()
    body = _b64encode(
        json.dumps(
            {
                "jti": uuid.uuid4().hex,
                "action": action,
                "payload": payload,
                "user_id": user_id,
                "tenant_id": tenant_id,
                "exp": int(time.time()) + ttl_seconds,
            },
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8")
    )
    return f"{body}.{_sign(body, secret)}"


def verify_action_token(
    token: str,
    *,
    user_id: int,
    tenant_id: int,
) -> dict[str, Any]:
    secret = _action_token_secret()
    try:
        body, signature = token.split(".", 1)
    except ValueError as exc:
        raise ActionTokenError("确认令牌格式无效") from exc

    if not hmac.compare_digest(_sign(body, secret), signature):
        raise ActionTokenError("确认令牌校验失败")

    try:
        data = json.loads(_b64decode(body))
    except (ValueError, TypeError) as exc:
        raise ActionTokenError("确认令牌格式无效") from exc

    if data.get("exp", 0) < int(time.time()):
        raise ActionTokenError("确认已过期，请重新发起")
    if data.get("user_id") != user_id or data.get("tenant_id") != tenant_id:
        raise ActionTokenError("确认令牌与当前登录身份不匹配")

    jti = data.get("jti")
    if not isinstance(jti, str) or _JTI_PATTERN.fullmatch(jti) is None:
        raise ActionTokenError("确认令牌内容无效")

    if not isinstance(data.get("action"), str) or not isinstance(data.get("payload"), dict):
        raise ActionTokenError("确认令牌内容无效")
    return data
