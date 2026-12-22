"""
AI 智能助手 API 路由

企业级特性：
  - 请求限流（防刷）
  - 认证鉴权（JWT Token）
  - 结构化日志
  - 错误码标准化
  - 响应格式统一

接口列表：
  POST /api/v1/ai/chat          - 发送消息（多轮对话）
  GET  /api/v1/ai/history       - 获取历史记录
  DELETE /api/v1/ai/history     - 清空历史记录
  GET  /api/v1/ai/intents       - 获取支持的意图列表（调试用）
"""

import json
import logging
import time
from datetime import datetime

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.agent.action_token import ActionTokenError, verify_action_token
from app.ai.agent.runtime import AgentRuntime
from app.ai.mcp_server import TOOL_SPECS, ToolContext, execute_tool, tool_context
from app.core.database import get_session
from app.core.exceptions import BusinessException
from app.deps.auth import get_current_user, get_redis_client
from app.modules.notification.service import record_audit

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/ai", tags=["AI 智能助手"])

# 确认接口幂等语义（A-1）：
#   - 幂等键以确认令牌的 jti 为准（一个令牌 = 一次确认），不再用 payload 指纹；
#     旧实现用 payload 指纹 + 24h TTL，业务失败不释放 → 首次因满员失败后，
#     24 小时内同一操作永远 409，"取消后再约同一节"也会被误拦。
#   - 执行成功：保留成功回执，令牌有效期内重放直接返回同一结果，不再写库。
#   - 执行失败（业务/系统异常）：立即释放标记，允许用户修正后用同一令牌重试。
#   - Redis 不可用：fail-closed（503）。写操作没有幂等保护时重放可能造成
#     重复预约 / 重复扣次，宁可拒绝执行；这与 lifespan 要求生产 Redis 可达一致。
IDEM_PROCESSING_MARKER = json.dumps({"state": "processing"})
# 处理中标记 TTL 取短值：即使释放失败（Redis 抖动）也会很快自动过期，
# 不会把同一操作锁死一整天。
IDEM_PROCESSING_TTL_SECONDS = 120
# 成功回执最长保留时间（另受令牌自身有效期约束）
IDEM_RESULT_MAX_TTL_SECONDS = 900

# session_id 只作为 Redis key 的一段：限制字符集与长度，避免超长/特殊字符 key。
# 仍未跨用户：SessionManager 的 key 始终带 user_id 前缀（见 session.py）。
SESSION_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=500)
    session_id: str = Field(default="default", pattern=SESSION_ID_PATTERN)


class ConfirmActionRequest(BaseModel):
    token: str = Field(..., min_length=10, max_length=4000)


class ChatResponse(BaseModel):
    code: int = 0
    msg: str = "success"
    data: dict | None = None


class HistoryResponse(BaseModel):
    code: int = 0
    msg: str = "success"
    data: list = []


async def get_agent_runtime(
    redis_client=Depends(get_redis_client),
    current_user=Depends(get_current_user),
) -> AgentRuntime:
    return AgentRuntime(
        redis_client=redis_client,
        user_id=current_user.get("user_id") if current_user else None,
        tenant_id=current_user.get("tenant_id") if current_user else None,
        role_id=current_user.get("role_id") if current_user else None,
    )


@router.post("/chat", response_model=ChatResponse)
async def chat(
    body: ChatRequest, request: Request, agent_runtime: AgentRuntime = Depends(get_agent_runtime)
):
    start_time = time.time()

    response_text = await agent_runtime.chat(user_input=body.message, session_id=body.session_id)

    state = await agent_runtime.session.get_state(body.session_id)
    has_pending_state = bool(state)
    latency_ms = int((time.time() - start_time) * 1000)

    data = {
        "response": response_text,
        "session_id": body.session_id,
        "timestamp": datetime.now().isoformat(),
        "has_pending_state": has_pending_state,
        "latency_ms": latency_ms,
        "pending_action": getattr(agent_runtime, "pending_action", None),
    }
    # 结构化 blocks / suggestions 仅在规则链生成时附带，缺省不出现（向后兼容）
    blocks = getattr(agent_runtime, "blocks", None)
    if blocks:
        data["blocks"] = blocks
    suggestions = getattr(agent_runtime, "suggestions", None)
    if suggestions:
        data["suggestions"] = suggestions

    return ChatResponse(code=0, msg="success", data=data)


async def _release_idempotency(redis_client, key: str) -> None:
    """失败后释放幂等标记：释放失败只记日志，不把业务失败放大成系统错误。

    标记 TTL 只有 ``IDEM_PROCESSING_TTL_SECONDS``，删除失败也会很快自动过期。
    """
    try:
        await redis_client.delete(key)
    except Exception:  # noqa: BLE001 - 释放失败不应影响已发生的业务结果
        logger.warning("[AI-CONFIRM] 释放幂等标记失败，将等待 TTL 自动过期")


async def _load_idempotent_result(redis_client, key: str) -> dict | None:
    """读取成功回执；无回执或读取失败都返回 None（由调用方按"处理中"处理）。"""
    try:
        raw = await redis_client.get(key)
    except Exception:  # noqa: BLE001 - 读取失败按"无回执"降级
        logger.warning("[AI-CONFIRM] 读取幂等回执失败")
        return None
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(value, dict) or value.get("state") != "success":
        return None
    return value


async def _store_idempotent_result(
    redis_client, key: str, *, reply: str, ttl_seconds: int
) -> None:
    """执行成功后写入回执；写入失败只记日志（Service 层的幂等/状态重检仍兜底）。"""
    try:
        await redis_client.set(
            key,
            json.dumps({"state": "success", "reply": reply}, ensure_ascii=False),
            ex=max(ttl_seconds, 60),
        )
    except Exception:  # noqa: BLE001 - 回执写失败不影响已成功的业务结果
        logger.warning("[AI-CONFIRM] 写入幂等回执失败，重放将按处理中拦截")


@router.post("/actions/confirm", response_model=ChatResponse)
async def confirm_action(
    body: ConfirmActionRequest,
    db: AsyncSession = Depends(get_session),
    redis_client=Depends(get_redis_client),
    current_user: dict = Depends(get_current_user),
):
    """两阶段确认：校验令牌 → 幂等 → 通过统一 Tool 入口执行 → 写审计。

    身份只取自已认证上下文；令牌内的 user_id / tenant_id 必须与之一致
    （``verify_action_token`` 校验），非本人 / 跨租户令牌直接 400。
    """
    user_id = int(current_user["user_id"])
    tenant_id = int(current_user["tenant_id"])

    try:
        data = verify_action_token(body.token, user_id=user_id, tenant_id=tenant_id)
    except ActionTokenError as exc:
        raise BusinessException(str(exc), code=400) from exc

    action = data["action"]
    payload = data["payload"]
    jti = data["jti"]
    spec = TOOL_SPECS.get(action)
    if spec is None or not spec.is_write:
        raise BusinessException("该操作不允许通过确认接口执行", code=400)

    if redis_client is None:
        raise BusinessException("服务暂不可用，请稍后再试", code=503)

    idem_key = f"ai:idem:{tenant_id}:{user_id}:{action}:{jti}"
    remaining = max(
        int(data.get("exp", 0)) - int(time.time()), IDEM_PROCESSING_TTL_SECONDS
    )
    result_ttl = min(remaining, IDEM_RESULT_MAX_TTL_SECONDS)

    try:
        acquired = await redis_client.set(
            idem_key,
            IDEM_PROCESSING_MARKER,
            nx=True,
            ex=IDEM_PROCESSING_TTL_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001 - Redis 故障 fail-closed
        logger.warning("[AI-CONFIRM] 幂等标记写入失败: action=%s", action)
        raise BusinessException("服务暂不可用，请稍后再试", code=503) from exc

    if not acquired:
        previous = await _load_idempotent_result(redis_client, idem_key)
        if previous is not None:
            # 同一令牌已执行成功：返回同一回执，绝不重复写库
            return ChatResponse(
                code=0,
                msg="success",
                data={
                    "action": action,
                    "success": True,
                    "reply": previous.get("reply", ""),
                    "idempotent_replay": True,
                    "timestamp": datetime.now().isoformat(),
                },
            )
        raise BusinessException("该操作正在处理中，请勿重复提交", code=409)

    ctx = ToolContext(
        user_id=user_id,
        tenant_id=tenant_id,
        role_id=current_user.get("role_id"),
        idempotency_key=jti,
    )
    try:
        with tool_context(ctx):
            outcome = await execute_tool(action, payload)
    except Exception as exc:
        # 系统异常同样必须释放幂等键，否则用户无法重试
        await _release_idempotency(redis_client, idem_key)
        await record_audit(
            db,
            tenant_id=tenant_id,
            user_id=user_id,
            action=f"ai.{action}",
            target_type=action,
            payload={
                "params": payload,
                "result_kind": "system_error",
                "error_type": type(exc).__name__,
                "confirmation_source": "user_confirm",
            },
        )
        await db.commit()
        raise

    if outcome.ok:
        await _store_idempotent_result(
            redis_client, idem_key, reply=outcome.text, ttl_seconds=result_ttl
        )
    else:
        # 业务失败（满员 / 状态不允许）必须释放，允许用户修正后重试
        await _release_idempotency(redis_client, idem_key)

    await record_audit(
        db,
        tenant_id=tenant_id,
        user_id=user_id,
        action=f"ai.{action}",
        target_type=action,
        payload={
            "params": payload,
            "result_kind": outcome.kind,
            "code": outcome.code,
            "error_type": outcome.error_type,
            "confirmation_source": "user_confirm",
            "success": outcome.ok,
        },
    )
    await db.commit()

    return ChatResponse(
        code=0 if outcome.ok else outcome.code or 400,
        msg="success" if outcome.ok else outcome.text,
        data={
            "action": action,
            "success": outcome.ok,
            "reply": outcome.text,
            "idempotent_replay": False,
            "timestamp": datetime.now().isoformat(),
        },
    )


@router.get("/history", response_model=HistoryResponse)
async def get_history(
    session_id: str = Query(default="default", pattern=SESSION_ID_PATTERN),
    agent_runtime: AgentRuntime = Depends(get_agent_runtime),
):
    messages = await agent_runtime.session.get_history(session_id)

    return HistoryResponse(
        data=[
            {
                "role": msg.get("role", "user"),
                "content": msg.get("content", ""),
                "timestamp": msg.get("timestamp", ""),
            }
            for msg in messages[-50:]
        ]
    )


@router.delete("/history")
async def clear_history(
    session_id: str = Query(default="default", pattern=SESSION_ID_PATTERN),
    agent_runtime: AgentRuntime = Depends(get_agent_runtime),
):
    await agent_runtime.session.clear(session_id)
    return {"code": 0, "msg": "已清空对话历史"}


@router.get("/intents")
async def get_supported_intents(current_user: dict = Depends(get_current_user)):
    from app.ai.agent.intent import IntentRecognizer

    recognizer = IntentRecognizer()

    # 意图清单唯一事实源为 IntentRecognizer.INTENTS，通过 list_intents() 只读枚举
    intents = recognizer.list_intents()

    return {"code": 0, "data": intents}
