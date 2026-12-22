"""
Agent 运行时核心
职责：对话循环、意图→Tool 调度、结果格式化

流程：
  用户输入 → IntentRecognizer → _execute_intent → Tool 函数 → 格式化回复
                                    ↑
                              SessionManager（上下文）
"""

import hashlib
import json
import logging
import time
import uuid
from typing import Any

from app.ai.agent.action_token import issue_action_token
from app.ai.agent.intent import IntentRecognizer
from app.ai.agent.loop import AgentLoop
from app.ai.agent.prompts import build_llm_messages
from app.ai.agent.prompts import build_system_messages as compose_system_messages
from app.ai.agent.session import SessionManager
from app.ai.harness.recorder import ToolExecutionRecorder
from app.ai.llm.base import LLMError
from app.ai.llm.factory import get_llm_provider, is_llm_enabled_for_tenant
from app.ai.mcp_server import (
    TOOL_SPECS,
    ToolContext,
    ToolOutcome,
    execute_tool,
    list_tool_definitions,
    tool_context,
)
from app.core.config import get_settings
from app.core.exceptions import BusinessException

# 第一阶段只读闸门：命中写意图时统一提示到小程序页面操作
WRITE_INTENT_REPLY = "预约/取消等操作请在小程序「排期」或「我的预约」页面完成。"

ACTION_LABELS = {
    "create_booking": "预约课程",
    "cancel_booking": "取消预约",
    "reschedule_booking": "改期预约",
    "manage_my_card": "管理会员卡",
}

# 会话内确认（与确认卡片同一语义）：只有明确肯定才执行写操作
CONFIRM_YES = {"是", "yes", "y", "确认", "确定"}
CONFIRM_NO = {"否", "no", "n", "取消", "不取消了"}

# 意图 → 可用 Tool 映射（用于 system prompt 能力声明与 trace 记录）
INTENT_TOOL_MAP: dict[str, tuple[str, ...]] = {
    "query_courses": ("query_courses",),
    "query_schedules": ("query_schedules",),
    "get_my_bookings": ("get_my_bookings",),
    "get_my_balance": ("get_my_balance",),
    "get_my_cards": ("get_my_cards",),
    "create_booking": ("query_schedules", "create_booking"),
    "cancel_booking": ("cancel_booking",),
    "reschedule_booking": ("reschedule_booking",),
    "get_my_card_transactions": ("get_my_card_transactions",),
    "recommend_card_for_schedule": ("recommend_card_for_schedule",),
    "get_schedule_detail": ("get_schedule_detail",),
    "get_booking_policy": ("get_booking_policy",),
    "manage_my_card": ("manage_my_card",),
}


class AgentRuntime:
    """
    Agent 运行时

    负责完整的对话流程：
    1. 接收用户输入
    2. 识别意图 + 提取参数
    3. 调用对应的 Tool
    4. 格式化自然语言回复
    5. 管理会话上下文
    """

    def __init__(
        self,
        redis_client=None,
        user_id: int | None = None,
        tenant_id: int | None = None,
        role_id: int | None = None,
        recorder: ToolExecutionRecorder | None = None,
    ):
        self.intent = IntentRecognizer()
        self.session = SessionManager(redis_client, user_id=user_id)
        self.user_id = user_id
        self.tenant_id = tenant_id
        self.role_id = role_id
        # 当前请求的 system messages；当前无真实 LLM 调用点，仅供日志验证与 P2 适配层复用
        self.system_messages: list[dict[str, str]] = []
        # 写操作拟执行结果（仅当前请求有效，由 HTTP 层序列化进响应）
        self.pending_action: dict | None = None
        # 结构化响应块（仅当前请求有效，由 HTTP 层序列化进响应）
        self.blocks: list[dict] | None = None
        self.suggestions: list[str] | None = None
        self.logger = logging.getLogger(__name__)
        # Tool 执行审计 + 写操作审计：尽力而为，记录失败不影响业务（可注入以便测试）
        self._tool_recorder = recorder or ToolExecutionRecorder()
        self._current_session_id = "default"

    # ============================================================
    # System Prompt 组装（P2 LLM 适配层可直接复用）
    # ============================================================

    def build_system_messages(self) -> list[dict[str, str]]:
        """按当前可信上下文组装 system messages，不参与规则引擎识别逻辑。"""
        tools: list[str] = []
        for tool_names in INTENT_TOOL_MAP.values():
            tools.extend(tool_names)
        return compose_system_messages(
            user_id=self.user_id,
            tenant_id=self.tenant_id,
            role_id=self.role_id,
            available_tools=tools,
        )

    def _system_prompt_meta(self) -> dict:
        """只暴露长度与指纹，避免把系统提示词原文写入日志。"""
        joined = "\n".join(msg["content"] for msg in self.system_messages)
        return {
            "messages": len(self.system_messages),
            "chars": len(joined),
            "fingerprint": hashlib.sha256(joined.encode("utf-8")).hexdigest()[:12],
        }

    async def chat(self, user_input: str, session_id: str = "default") -> str:
        """
        对话入口：处理用户输入，返回回复

        流程：
          1. 获取分布式锁（防止并发）
          2. 检查中间状态（多轮对话）
          3. 识别意图
          4. 调用对应 Tool
          5. 格式化结果返回
          6. 释放锁
        """
        started_at = time.perf_counter()
        self._current_session_id = session_id
        # 每个请求重置当前请求级别的响应附加字段，避免上一轮残留
        self.pending_action = None
        self.blocks = None
        self.suggestions = None
        trace = self._new_trace(session_id, user_input)
        # 规则链路仍使用含明文身份的 system messages（仅用于日志元数据与既有链路）
        self.system_messages = self.build_system_messages()
        trace["system_prompt"] = self._system_prompt_meta()

        lock_key = self.session._lock_scope_key(session_id)
        lock_acquired = False
        lock_token: str | None = None

        try:
            step_started = time.perf_counter()
            lock_token = await self._acquire_lock(lock_key)
            lock_acquired = lock_token is not None
            trace["step_ms"]["lock"] = self._elapsed_ms(step_started)

            if not lock_acquired:
                self.logger.warning(f"并发拦截: session={session_id}, 获取锁失败")
                trace["status"] = "business_error"
                trace["error"] = "concurrency_limited"
                return "⏳ 正在处理您的上一个请求，请稍候..."

            step_started = time.perf_counter()
            state = await self.session.get_state(session_id)
            trace["step_ms"]["state_read"] = self._elapsed_ms(step_started)
            if state:
                if is_llm_enabled_for_tenant(self.tenant_id):
                    # LLM 模式不沿用规则链路的写操作中间状态，避免误触发预约/取消
                    await self.session.clear_state(session_id)
                    self.logger.info(
                        f"LLM 模式清理遗留状态: session={session_id}, "
                        f"action={state.get('action')}"
                    )
                else:
                    trace["intent"] = f"pending_state:{state.get('action')}"
                    self.logger.info(
                        f"状态恢复: session={session_id}, action={state.get('action')}, "
                        f"input_length={len(user_input)}"
                    )
                    # A-7：确认态续接回合同样必须写入历史（此前只有主流程写），
                    # 否则多轮里用户回复与助手回复缺失，LLM 上下文与「历史」接口都不完整。
                    return await self._chat_with_pending_state(
                        user_input, session_id, state, trace=trace
                    )

            user_input = user_input.strip()
            if not user_input:
                return "您好，请问有什么可以帮您？"

            step_started = time.perf_counter()
            await self.session.add_message(session_id, "user", user_input)
            trace["step_ms"]["history_write_user"] = self._elapsed_ms(step_started)

            # 分流：启用 LLM 的租户走 Function Calling，其余保持原规则链路
            if is_llm_enabled_for_tenant(self.tenant_id):
                response = await self._chat_with_llm(user_input, session_id, trace)
            else:
                response = await self._legacy_chat_guarded(user_input, session_id, trace)

            step_started = time.perf_counter()
            await self.session.add_message(session_id, "assistant", response)
            trace["step_ms"]["history_write_assistant"] = self._elapsed_ms(step_started)

            return response

        except Exception as exc:
            # 兜底异常：记录 trace 后继续上抛，交由统一异常体系处理
            trace["status"] = "system_error"
            trace["error"] = type(exc).__name__
            self.logger.error(
                f"AI 对话未捕获异常: session={session_id}, error_type={type(exc).__name__}"
            )
            raise

        finally:
            trace["latency_ms"] = self._elapsed_ms(started_at)
            self._emit_trace(trace)
            if lock_acquired:
                await self._release_lock(lock_key, lock_token)

    # ============================================================
    # LLM 分支（Phase 1：单轮 / 双轮只读 Function Calling）
    # ============================================================

    async def _chat_with_llm(self, user_input: str, session_id: str, trace: dict) -> str:
        """走 LLM Function Calling；任何 LLM 故障都回退到规则链路。"""
        settings = get_settings()
        self.pending_action = None

        try:
            # 清理规则链路的遗留中间状态，避免写流程被误触发
            await self.session.clear_state(session_id)

            ctx = self._tool_context()
            if ctx is None:
                trace["mode"] = "llm"
                trace["fallback_reason"] = "missing_context"
                return "请先登录后再使用该功能"

            # 写工具可见性：必须同时满足「总开关开启」且「只读闸门关闭」
            allow_write = getattr(settings, "AI_LLM_WRITE_TOOLS", False) and not settings.AI_LLM_READONLY_ONLY
            tools = await list_tool_definitions(ctx, readonly_only=not allow_write)
            allowed_tools = {tool["function"]["name"] for tool in tools}

            history = await self._llm_history(session_id, user_input)
            messages = build_llm_messages(
                user_input=user_input,
                history=history,
                history_limit=getattr(settings, "AI_LLM_HISTORY_LIMIT", 6),
                history_max_chars=getattr(settings, "AI_LLM_HISTORY_MAX_CHARS", 2000),
                # 提示词口径必须与实际下发的工具集一致（A-6）
                write_tools_enabled=allow_write,
            )

            loop = AgentLoop(
                get_llm_provider(),
                max_loops=settings.AI_LLM_MAX_TOOL_LOOPS,
                total_budget_ms=settings.AI_LLM_TOTAL_BUDGET_MS,
            )

            async def executor(tool_name: str, arguments: dict) -> ToolOutcome:
                return await self._call_tool(trace, f"llm_tool_{tool_name}", tool_name, arguments)

            result = await loop.run(
                messages=messages,
                tools=tools,
                allowed_tools=allowed_tools,
                executor=executor,
            )

            trace["mode"] = "llm"
            trace["llm_calls"] = result.llm_calls
            trace["provider"] = "ark"
            trace["fallback_reason"] = result.fallback_reason

            if result.proposed_action:
                self.pending_action = self._build_pending_action(result.proposed_action)
                trace["proposed_action"] = result.proposed_action["action"]

            # 预算耗尽时优先保证可用回复：回退规则链路
            if result.fallback_reason == "budget_exceeded":
                trace["mode"] = "llm_fallback"
                return await self._legacy_chat_guarded(user_input, session_id, trace)

            return result.reply

        except LLMError as exc:
            trace["mode"] = "llm_fallback"
            trace["fallback_reason"] = type(exc).__name__
            self.logger.warning(
                "LLM 调用失败回退规则链路: session=%s, error_type=%s",
                session_id,
                type(exc).__name__,
            )
            return await self._legacy_chat_guarded(user_input, session_id, trace)

        except Exception as exc:
            trace["mode"] = "llm_fallback"
            trace["fallback_reason"] = "unexpected_error"
            self.logger.warning(
                "LLM 分支未捕获异常回退规则链路: session=%s, error_type=%s",
                session_id,
                type(exc).__name__,
            )
            return await self._legacy_chat_guarded(user_input, session_id, trace)

    async def _llm_history(self, session_id: str, user_input: str) -> list[dict[str, str]]:
        """取全部已存消息（调用方已先写入当前用户消息，需要剔除）；裁剪由 prompts 负责。"""
        raw = await self.session.get_history(session_id)
        # raw[-1] 是最后一个元素，即当前用户消息
        if raw and raw[-1].get("role") == "user" and raw[-1].get("content") == user_input:
            raw = raw[:-1]

        return [
            {"role": item["role"], "content": item["content"]}
            for item in raw
            if item.get("role") in ("user", "assistant") and isinstance(item.get("content"), str)
        ]

    async def _legacy_chat_guarded(self, user_input: str, session_id: str, trace: dict) -> str:
        """原规则链路（意图识别 → Tool 执行），保持既有行为。

        仅当当前租户已启用 LLM 且开启只读闸门时，拦截写意图；
        LLM 未启用时行为与接入前完全一致。
        """
        settings = get_settings()

        step_started = time.perf_counter()
        result = self.intent.recognize(user_input)
        intent_name = result["intent"]
        params = result["params"]
        trace["intent"] = intent_name
        trace["step_ms"]["intent"] = self._elapsed_ms(step_started)

        self.logger.info(
            f"意图识别: session={session_id}, intent={intent_name}, params={params}"
        )

        if (
            settings.AI_LLM_READONLY_ONLY
            and is_llm_enabled_for_tenant(self.tenant_id)
            and intent_name in {"create_booking", "cancel_booking", "reschedule_booking", "manage_my_card"}
        ):
            self.logger.info(
                f"只读闸门拦截写意图: session={session_id}, intent={intent_name}"
            )
            return WRITE_INTENT_REPLY

        if intent_name == "unknown":
            response = self._handle_unknown(user_input)
            self.logger.warning(
                f"未知意图: session={session_id}, input_length={len(user_input)}"
            )
        else:
            response = await self._execute_intent(
                intent_name, params, session_id, trace=trace
            )
            if trace["status"] == "success":
                self.logger.info(f"Tool调用成功: session={session_id}, intent={intent_name}")

        return response

    # ============================================================
    # 结构化 trace（只写日志，不落库、不影响业务结果）
    # ============================================================

    @staticmethod
    def _mask_session_id(session_id: str) -> str:
        """session_id 截断脱敏，避免日志过长。"""
        if not session_id:
            return ""
        if len(session_id) <= 16:
            return session_id
        return f"{session_id[:12]}..."

    def _new_trace(self, session_id: str, user_input: str) -> dict:
        return {
            "event": "ai_chat_trace",
            "session_id": self._mask_session_id(session_id),
            "user_id": self.user_id,
            "tenant_id": self.tenant_id,
            # 不记录消息正文，只记录长度
            "input_length": len(user_input or ""),
            "intent": None,
            "tools": [],
            "step_ms": {},
            "latency_ms": None,
            "status": "success",
            "error": None,
            # Phase 1 新增字段（只增不减）：mode / llm_calls / fallback_reason
            "mode": "rule",
            "llm_calls": 0,
            "fallback_reason": None,
        }

    def _emit_trace(self, trace: dict) -> None:
        try:
            self.logger.info(
                "ai_chat_trace %s",
                json.dumps(trace, ensure_ascii=False, separators=(",", ":")),
            )
        except Exception:
            # 日志失败不得影响业务结果
            pass

    @staticmethod
    def _elapsed_ms(started_at: float) -> int:
        return int((time.perf_counter() - started_at) * 1000)

    @staticmethod
    def _mark_error(trace: dict | None, status: str, exc: Exception) -> None:
        if trace is not None:
            trace["status"] = status
            trace["error"] = type(exc).__name__

    def _build_pending_action(self, proposed: dict, display: dict | None = None) -> dict | None:
        """把模型产出的「拟执行」包装成前端确认卡片数据（含防篡改令牌）。

        ``display`` 是纯展示字段（课程名/时间/卡名等），只用于前端确认卡片渲染，
        不进入令牌签名（令牌只签 action + payload + 身份）。
        """
        if not self.user_id or not self.tenant_id:
            return None
        action = proposed.get("action")
        payload = proposed.get("payload")
        if not isinstance(action, str) or not isinstance(payload, dict):
            return None
        pending = {
            "token": issue_action_token(
                action=action,
                payload=payload,
                user_id=int(self.user_id),
                tenant_id=int(self.tenant_id),
            ),
            "action": action,
            "label": ACTION_LABELS.get(action, "确认操作"),
            "payload": payload,
        }
        if display:
            pending["display"] = display
        return pending

    async def _build_display(self, action: str, payload: dict) -> dict | None:
        """为确认卡片构造纯展示字段（不进令牌签名）。

        通过 Service 查询展示数据；任何异常都回退到基于 ID 的文案，不阻塞确认流程。
        遵守分层：只调 Service，不直连 Repository / DB。
        """
        # 延迟导入，避免模块级循环依赖
        from app.core.database import SessionLocal
        from app.modules.booking.service import BookingService
        from app.modules.membership.service import MembershipCardService
        from app.modules.schedule.service import ScheduleService

        async def _schedule_display(sid: int) -> dict:
            async with SessionLocal() as db:
                s = await ScheduleService().get_schedule_by_id(db, int(sid))
                start = s.start_at.strftime("%Y-%m-%d %H:%M") if s.start_at else "待定"
                end = s.end_at.strftime("%H:%M") if s.end_at else "待定"
                return {
                    "course_name": s.course_name or "课程",
                    "time": f"{start} - {end}",
                    "teacher_name": s.teacher_name or "待定",
                    "classroom_name": s.classroom_name or "待定",
                }

        async def _booking_display(bid: int) -> dict:
            async with SessionLocal() as db:
                b = await BookingService().get_booking_by_id(
                    db, int(bid), current_user={"user_id": self.user_id, "tenant_id": self.tenant_id}
                )
                start = b.start_at.strftime("%Y-%m-%d %H:%M") if b.start_at else "待定"
                return {"course_name": b.course_name or "课程", "time": start}

        try:
            if action == "create_booking":
                sid = payload.get("schedule_id")
                if sid is None:
                    return None
                info = await _schedule_display(int(sid))
                return {
                    "summary": f"{info['course_name']} · {info['time']} · {info['teacher_name']} · {info['classroom_name']}",
                    "fields": info,
                }
            if action == "cancel_booking":
                bid = payload.get("booking_id")
                if bid is None:
                    return None
                info = await _booking_display(int(bid))
                return {
                    "summary": f"{info['course_name']} · {info['time']}",
                    "fields": info,
                }
            if action == "reschedule_booking":
                bid = payload.get("booking_id")
                nsid = payload.get("new_schedule_id")
                if bid is None or nsid is None:
                    return None
                old = await _booking_display(int(bid))
                new = await _schedule_display(int(nsid))
                return {
                    "summary": f"{old['course_name']}：{old['time']} → {new['time']}",
                    "fields": {"old": old, "new": new},
                }
            if action == "manage_my_card":
                cid = payload.get("card_id")
                op = payload.get("op")
                if cid is None:
                    return None
                op_label = "激活" if op == "activate" else ("解冻" if op == "unfreeze" else op)
                async with SessionLocal() as db:
                    card = await MembershipCardService().get_card_for_requester(
                        db, int(cid), int(self.tenant_id or 0), int(self.user_id or 0)
                    )
                    name = getattr(card, "product_name", None) or "会员卡"
                return {
                    "summary": f"{op_label}：{name}",
                    "fields": {"card_name": name, "operation": op_label},
                }
        except Exception:  # noqa: BLE001 - 展示数据查询失败不阻塞确认流程
            self.logger.warning("构造确认卡片展示数据失败: action=%s", action, exc_info=True)
            # 回退：基于 ID 的纯文本展示
            if action == "create_booking":
                return {"summary": f"排期 #{payload.get('schedule_id')}"}
            if action == "cancel_booking":
                return {"summary": f"预约 #{payload.get('booking_id')}"}
            if action == "reschedule_booking":
                return {"summary": f"预约 #{payload.get('booking_id')} → 排期 #{payload.get('new_schedule_id')}"}
            if action == "manage_my_card":
                op_label = "激活" if payload.get("op") == "activate" else "解冻"
                return {"summary": f"{op_label}：卡 #{payload.get('card_id')}"}
        return None

    async def _propose_booking_confirm(
        self, session_id: str, schedule_id: int, summary: str = ""
    ) -> str:
        """写操作第一阶段（规则链）：只生成确认态 + 确认令牌，绝不写库。

        与取消预约保持一致的两阶段语义：用户明确回复「是 / 确认」（或点击确认
        卡片走 ``/ai/actions/confirm``）后，才进入 Service 执行。
        """
        try:
            schedule_id = int(schedule_id)
        except (TypeError, ValueError):
            return "排期编号无效，请重新选择"

        payload = {"schedule_id": schedule_id}
        display = await self._build_display("create_booking", payload)
        self.pending_action = self._build_pending_action(
            {"action": "create_booking", "payload": payload}, display=display
        )

        await self.session.set_state(
            session_id,
            {
                "action": "confirming_write",
                "action_name": "create_booking",
                "payload": payload,
                "summary": summary,
            },
        )

        target = f"：{summary}" if summary else f"（排期 #{schedule_id}）"
        return (
            f"即将为您预约课程{target}\n\n"
            f"请回复：\n"
            f'• "是" 或 "确认" → 执行预约\n'
            f'• "否" 或 "取消" → 放弃本次预约\n\n'
            f"（也可点击确认卡片完成确认）"
        )

    def _tool_context(self) -> ToolContext | None:
        """把已认证的用户 / 租户上下文转成 Tool 可信上下文。

        身份只来自 Runtime 构造参数（HTTP 层 ``get_current_user``），
        不接受 LLM 输出；缺失时由 ``execute_tool`` 统一返回“请先登录”。
        """
        if not self.user_id or not self.tenant_id:
            return None
        return ToolContext(
            user_id=int(self.user_id),
            tenant_id=int(self.tenant_id),
            role_id=self.role_id,
        )

    async def _call_tool(
        self,
        trace: dict | None,
        step: str,
        tool_name: str,
        arguments: dict,
    ) -> ToolOutcome:
        """通过统一入口执行 Tool，并记录名称与耗时（失败以 ToolOutcome 返回，不抛出）。

        身份信任边界：``execute_tool`` 不接受身份参数，Runtime 必须先把自己从
        已认证 HTTP 上下文得到的 ``ToolContext`` 绑定到 ContextVar，再发起调用。
        """
        started_at = time.perf_counter()
        ctx = self._tool_context()
        execution_id: str | None = None
        outcome: ToolOutcome | None = None
        try:
            if ctx is None:
                # 未登录 / 上下文缺失：与 Tool 层保持同一套拒绝语义
                outcome = ToolOutcome(
                    "business_error",
                    "请先登录后再使用该功能",
                    code=401,
                    error_type="AuthenticationError",
                )
                return outcome
            # 先查可复用结果；命中则直接返回，未命中落 running 后执行
            execution_id, cached = await self._tool_recorder.start_or_reuse(
                tenant_id=ctx.tenant_id,
                user_id=ctx.user_id,
                session_id=self._current_session_id,
                tool_name=tool_name,
                arguments=arguments,
            )
            if cached is not None:
                outcome = ToolOutcome(
                    "success",
                    cached.result_text or "",
                    data=cached.result_data,
                )
                return outcome
            with tool_context(ctx):
                outcome = await execute_tool(tool_name, arguments)
                return outcome
        finally:
            latency_ms = self._elapsed_ms(started_at)
            if ctx is not None:
                status = self._tool_status(outcome)
                await self._tool_recorder.finish(
                    tenant_id=ctx.tenant_id,
                    execution_id=execution_id,
                    status=status,
                    # PII 最小化：优先落摘要（storage_text），记录器再做手机号脱敏
                    result_text=outcome.storage_text if outcome else None,
                    result_data=outcome.data if outcome else None,
                    error_type=outcome.error_type if outcome else "UnhandledException",
                    latency_ms=latency_ms,
                )
                await self._audit_write_tool(ctx, tool_name, arguments, outcome, status)
            if trace is not None:
                trace["tools"].append(tool_name)
                trace["step_ms"][step] = latency_ms

    async def _audit_write_tool(
        self,
        ctx: ToolContext,
        tool_name: str,
        arguments: dict,
        outcome: ToolOutcome | None,
        status: str,
    ) -> None:
        """规则链直调写操作也必须落执行审计（audit_logs，复用现有记录器）。

        LLM 链的写操作一律经 ``/ai/actions/confirm`` 执行并在那里写审计；
        规则链（生产默认路径）此前完全没有审计，这里补齐同一张表、同一口径。
        """
        spec = TOOL_SPECS.get(tool_name)
        if spec is None or not spec.is_write:
            return
        await self._tool_recorder.record_write_audit(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            tool_name=tool_name,
            arguments=arguments,
            status=status,
            result_text=outcome.storage_text if outcome else None,
            error_type=outcome.error_type if outcome else "UnhandledException",
            confirmation_source="session_confirm",
        )

    @staticmethod
    def _tool_status(outcome: ToolOutcome | None) -> str:
        """把 ToolOutcome 映射为审计状态；未返回结果视为系统异常。"""
        if outcome is None:
            return "system_error"
        if outcome.ok:
            return "success"
        if outcome.kind in ("business_error", "system_error"):
            return outcome.kind
        return "system_error"

    def _handle_outcome(
        self, trace: dict | None, outcome: ToolOutcome, formatter=None
    ) -> str:
        """把 ToolOutcome 转成最终回复；错误文本已由 Tool 层脱敏，不再回显内部细节。"""
        if outcome.ok:
            return formatter(outcome.text) if formatter else outcome.text
        if trace is not None:
            trace["status"] = outcome.kind
            trace["error"] = outcome.error_type
        return outcome.text

    # ============================================================
    # 结构化 blocks 构造（从 Tool outcome.data，不二次查库）
    # ============================================================

    def _set_blocks(self, blocks: list[dict]) -> None:
        """设置当前请求的结构化响应块。"""
        self.blocks = blocks

    @staticmethod
    def _build_schedule_list_block(schedules: list[dict]) -> dict:
        items = []
        for s in schedules:
            items.append(
                {
                    "schedule_id": int(s.get("id") or 0),
                    "course_name": str(s.get("course_name") or "课程"),
                    "start_at": str(s.get("date", "")),
                    "end_at": str(s.get("time", "")),
                    "teacher_name": str(s.get("teacher") or "待定"),
                    "remaining": int(s.get("remaining", 0)),
                    "capacity": int(s.get("capacity", 0)),
                }
            )
        return {"type": "schedule_list", "items": items}

    @staticmethod
    def _build_schedule_detail_block(data: dict) -> dict:
        return {
            "type": "schedule_list",
            "items": [
                {
                    "schedule_id": int(data.get("schedule_id") or 0),
                    "course_name": str(data.get("course_name") or "课程"),
                    "start_at": str(data.get("start_at") or ""),
                    "end_at": str(data.get("end_at") or ""),
                    "teacher_name": str(data.get("teacher_name") or "待定"),
                    "remaining": int(data.get("remaining", 0)),
                    "capacity": int(data.get("capacity", 0)),
                }
            ],
        }

    @staticmethod
    def _build_booking_list_block(items: list[dict]) -> dict:
        return {
            "type": "booking_list",
            "items": [
                {
                    "booking_id": int(b.get("booking_id") or 0),
                    "course_name": str(b.get("course_name") or "课程"),
                    "start_at": str(b.get("start_at") or ""),
                    "status": str(b.get("status") or ""),
                }
                for b in items
            ],
        }

    @staticmethod
    def _build_course_list_block(items: list[dict]) -> dict:
        block_items = []
        for c in items:
            name = str(c.get("name") or "课程")
            category = str(c.get("category") or "未分类")
            level = str(c.get("level") or "未知难度")
            duration = int(c.get("duration_minutes", 0) or 0)
            price = float(c.get("price", 0) or 0)
            subtitle_parts = [f"{category}·{level}"]
            if duration:
                subtitle_parts.append(f"{duration}分钟")
            subtitle_parts.append(f"¥{price}")
            block_items.append(
                {
                    "course_id": int(c.get("course_id") or 0),
                    "title": name,
                    "subtitle": "  ".join(subtitle_parts),
                    "name": name,
                    "category": category,
                    "level": level,
                    "duration_minutes": duration,
                    "price": price,
                }
            )
        return {"type": "course_list", "items": block_items}

    @staticmethod
    def _build_card_list_block(items: list[dict]) -> dict:
        return {
            "type": "card_list",
            "items": [
                {
                    "card_id": int(c.get("card_id") or 0),
                    "card_name": str(c.get("card_name") or "会员卡"),
                    "remaining_credits": c.get("remaining_credits"),
                    "expire_at": c.get("expire_at"),
                    "available_reason": "有效",
                }
                for c in items
            ],
        }

    @staticmethod
    def _build_card_recommendation_block(data: dict) -> dict:
        return {
            "type": "card_recommendation",
            "card_id": int(data.get("card_id") or 0),
            "card_name": str(data.get("card_name") or "会员卡"),
            "remaining_credits": data.get("remaining_credits"),
            "expire_at": data.get("expire_at"),
            "available_reason": str(data.get("available_reason") or ""),
        }

    @staticmethod
    def _build_transaction_list_block(items: list[dict]) -> dict:
        return {
            "type": "transaction_list",
            "items": [
                {
                    "time": str(t.get("time") or ""),
                    "operation_type": str(t.get("operation_type") or ""),
                    "change_amount": t.get("change_amount"),
                    "balance_after": t.get("balance_after"),
                    "card_name": str(t.get("card_name") or ""),
                }
                for t in items
            ],
        }

    async def _execute_intent(
        self,
        intent_name: str,
        params: dict,
        session_id: str = "default",
        trace: dict | None = None,
    ) -> str:
        """
        根据意图调用对应的 Tool 并格式化返回
        Tool 映射表：
          query_courses    → 搜索课程
          query_schedules  → 查询排期
          get_my_bookings  → 我的预约
          get_my_balance   → 课时余额
          create_booking   → 创建预约
          cancel_booking   → 取消预约
        """
        try:
            if intent_name == "query_courses":
                outcome = await self._call_tool(
                    trace,
                    "tool_query_courses",
                    "query_courses",
                    {"keyword": params.get("keyword", "")},
                )
                if outcome.ok and outcome.data and outcome.data.get("items"):
                    self._set_blocks([self._build_course_list_block(outcome.data["items"])])
                return self._handle_outcome(trace, outcome, self._format_courses)

            elif intent_name == "query_schedules":
                outcome = await self._call_tool(
                    trace,
                    "tool_query_schedules",
                    "query_schedules",
                    {"date": params.get("date"), "keyword": params.get("keyword", "")},
                )
                if outcome.ok and outcome.data and outcome.data.get("schedules"):
                    self._set_blocks([self._build_schedule_list_block(outcome.data["schedules"])])
                return self._handle_outcome(trace, outcome, self._format_schedules)

            elif intent_name == "get_my_bookings":
                outcome = await self._call_tool(
                    trace,
                    "tool_get_my_bookings",
                    "get_my_bookings",
                    {"status": params.get("status")},
                )
                if outcome.ok and outcome.data and outcome.data.get("items"):
                    self._set_blocks([self._build_booking_list_block(outcome.data["items"])])
                return self._handle_outcome(trace, outcome, self._format_bookings)

            elif intent_name == "get_my_balance":
                outcome = await self._call_tool(
                    trace,
                    "tool_get_my_balance",
                    "get_my_balance",
                    {},
                )
                return self._handle_outcome(trace, outcome, self._format_balance)

            elif intent_name == "get_my_cards":
                outcome = await self._call_tool(
                    trace,
                    "tool_get_my_cards",
                    "get_my_cards",
                    {},
                )
                if outcome.ok and outcome.data and outcome.data.get("items"):
                    self._set_blocks([self._build_card_list_block(outcome.data["items"])])
                return self._handle_outcome(trace, outcome)

            elif intent_name == "card_rule":
                return (
                    "会员卡与课程类型需一一对应：\n"
                    "• 常规课 → 常规课会员卡\n"
                    "• 特色课 → 特色课会员卡\n"
                    "• 私教课 → 私教次卡\n\n"
                    "未指定课程类型的卡不可用于预约。"
                )

            elif intent_name == "create_booking":
                if not self.user_id:
                    return "请先登录后再预约课程"

                if "schedule_id" not in params:
                    outcome = await self._call_tool(
                        trace,
                        "tool_query_schedules_for_booking",
                        "query_schedules",
                        {"date": params.get("date"), "keyword": params.get("keyword", "")},
                    )
                    if not outcome.ok:
                        return outcome.text
                    raw = outcome.text

                    schedules = self._parse_schedules(raw, outcome.data)

                    if not schedules:
                        return f"没有找到符合条件的排期\n{raw}"

                    await self.session.set_state(
                        session_id,
                        {
                            "action": "selecting_schedule",
                            "schedules": schedules,
                            "keyword": params.get("keyword", ""),
                            "date": params.get("date"),
                        },
                    )

                    return self._format_schedule_options(schedules)

                # 写操作第一阶段：只生成确认态 + 确认令牌，不写库
                return await self._propose_booking_confirm(
                    session_id, params["schedule_id"]
                )

            elif intent_name == "cancel_booking":
                if not self.user_id:
                    return "请先登录后再取消预约"

                if "booking_id" not in params:
                    return "请告诉我您想取消哪个预约（例如：取消预约 1001）"

                state_data = {
                    "action": "confirming_cancel",
                    "booking_id": params["booking_id"],
                }

                await self.session.set_state(session_id, state_data)
                # 同步产出确认卡片令牌，前端也可走 /ai/actions/confirm 完成确认
                cancel_payload = {"booking_id": params["booking_id"]}
                cancel_display = await self._build_display("cancel_booking", cancel_payload)
                self.pending_action = self._build_pending_action(
                    {"action": "cancel_booking", "payload": cancel_payload},
                    display=cancel_display,
                )

                self.logger.info(
                    f"存入取消确认状态: session={session_id}, booking_id={params['booking_id']}"
                )

                verify_state = await self.session.get_state(session_id)
                self.logger.info(f"验证状态存储: session={session_id}, state={verify_state}")

                return (
                    f"您确定要取消预约 #{params['booking_id']} 吗？\n\n"
                    f"请回复：\n"
                    f'• "是" 或 "确认" → 执行取消\n'
                    f'• "否" 或 "取消" → 保留预约'
                )

            elif intent_name == "get_schedule_detail":
                if "schedule_id" not in params:
                    return "请告诉我您想查看哪个排期的详情（例如：排期 501 详情）"
                outcome = await self._call_tool(
                    trace,
                    "tool_get_schedule_detail",
                    "get_schedule_detail",
                    {"schedule_id": params["schedule_id"]},
                )
                if outcome.ok and outcome.data:
                    self._set_blocks([self._build_schedule_detail_block(outcome.data)])
                return self._handle_outcome(trace, outcome)

            elif intent_name == "get_booking_policy":
                outcome = await self._call_tool(
                    trace, "tool_get_booking_policy", "get_booking_policy", {}
                )
                return self._handle_outcome(trace, outcome)

            elif intent_name == "get_my_card_transactions":
                outcome = await self._call_tool(
                    trace,
                    "tool_get_my_card_transactions",
                    "get_my_card_transactions",
                    {"card_id": params.get("card_id")},
                )
                if outcome.ok and outcome.data and outcome.data.get("items"):
                    self._set_blocks([self._build_transaction_list_block(outcome.data["items"])])
                return self._handle_outcome(trace, outcome)

            elif intent_name == "recommend_card_for_schedule":
                if "schedule_id" not in params:
                    return "请告诉我要为哪个排期推荐卡（例如：排期 501 用什么卡）"
                outcome = await self._call_tool(
                    trace,
                    "tool_recommend_card_for_schedule",
                    "recommend_card_for_schedule",
                    {"schedule_id": params["schedule_id"]},
                )
                if outcome.ok and outcome.data and outcome.data.get("card_id"):
                    self._set_blocks([self._build_card_recommendation_block(outcome.data)])
                return self._handle_outcome(trace, outcome)

            elif intent_name == "reschedule_booking":
                if not self.user_id:
                    return "请先登录后再改期预约"
                booking_id = params.get("booking_id")
                new_schedule_id = params.get("new_schedule_id")
                if booking_id is None:
                    return "请告诉我您想改期哪个预约（例如：改期 1001 到 2002）"
                if new_schedule_id is None:
                    await self.session.set_state(
                        session_id,
                        {
                            "action": "collecting_reschedule",
                            "booking_id": booking_id,
                        },
                    )
                    return f"请回复目标排期 ID（将把预约 #{booking_id} 改到该排期）"
                payload = {
                    "booking_id": int(booking_id),
                    "new_schedule_id": int(new_schedule_id),
                }
                display = await self._build_display("reschedule_booking", payload)
                self.pending_action = self._build_pending_action(
                    {"action": "reschedule_booking", "payload": payload}, display=display
                )
                await self.session.set_state(
                    session_id,
                    {
                        "action": "confirming_write",
                        "action_name": "reschedule_booking",
                        "payload": payload,
                    },
                )
                return (
                    f"即将把预约 #{booking_id} 改期到排期 #{new_schedule_id}\n\n"
                    f'请回复 "是" 确认改期，或 "否" 取消本次操作。'
                )

            elif intent_name == "manage_my_card":
                if not self.user_id:
                    return "请先登录后再管理会员卡"
                op = params.get("op")
                card_id = params.get("card_id")
                if op not in ("activate", "unfreeze"):
                    return "请说明操作类型：激活卡 或 解冻卡（例如：激活卡 123）"
                if card_id is None:
                    await self.session.set_state(
                        session_id,
                        {
                            "action": "collecting_manage_card",
                            "op": op,
                        },
                    )
                    op_label = "激活" if op == "activate" else "解冻"
                    return f"请回复要{op_label}的会员卡 ID"
                payload = {"card_id": int(card_id), "op": op}
                display = await self._build_display("manage_my_card", payload)
                self.pending_action = self._build_pending_action(
                    {"action": "manage_my_card", "payload": payload}, display=display
                )
                await self.session.set_state(
                    session_id,
                    {
                        "action": "confirming_write",
                        "action_name": "manage_my_card",
                        "payload": payload,
                    },
                )
                op_label = "激活" if op == "activate" else "解冻"
                return (
                    f"即将{op_label}会员卡 #{card_id}\n\n"
                    f'请回复 "是" 确认，或 "否" 取消本次操作。'
                )

            else:
                return self._handle_unknown(intent_name)

        except BusinessException as exc:
            self._mark_error(trace, "business_error", exc)
            return self._handle_business_error(exc)
        except Exception as exc:
            self._mark_error(trace, "system_error", exc)
            return self._handle_business_error(exc)

    async def _chat_with_pending_state(
        self, user_input: str, session_id: str, state: dict, trace: dict | None = None
    ) -> str:
        """确认态续接回合：补写用户 / 助手消息后再交给状态机处理（A-7）。"""
        cleaned = user_input.strip()
        if not cleaned:
            return "您好，请问有什么可以帮您？"

        await self.session.add_message(session_id, "user", cleaned)
        response = await self._handle_pending_state(
            cleaned, session_id, state, trace=trace
        )
        await self.session.add_message(session_id, "assistant", response)
        return response

    async def _handle_pending_state(
        self, user_input: str, session_id: str, state: dict, trace: dict | None = None
    ):
        """
        处理多轮对话的中间状态

        场景示例：
          第1轮：用户说"帮我约瑜伽课"
                 → 查排期 → 存状态 {action: "selecting_schedule", schedules: [...]}
                 → 返回选项 [1] 14:00 王老师 / [2] 16:00 李老师

          第2轮：用户回复"1"
                 → 解析选择 → 存确认态 {action: "confirming_write", payload: {...}}
                 → 返回确认提示 + 确认令牌，不写库

          第3轮：用户回复"是"
                 → 执行 create_booking（Service）→ 清状态 → 返回结果
        """
        self.logger.info(
            f"处理中间状态: session={session_id}, action={state.get('action')}, "
            f"input_length={len(user_input)}"
        )

        if state["action"] == "selecting_schedule":
            schedules = state.get("schedules", [])

            selection = self._parse_user_selection(user_input, len(schedules))

            if selection is None:
                return (
                    f"无法识别您的选择「{user_input}」\n\n"
                    f'请回复数字，如 "1"、"2" 或 "第1个"\n\n'
                    f"{self._format_schedule_options(schedules)}"
                )

            selected_schedule = schedules[selection - 1]

            self.logger.info(
                f"用户选择排期: session={session_id}, selection={selection}, "
                f"schedule_id={selected_schedule['id']}"
            )

            # 关键修复（A-2）：选择排期不再直接写库，先进入显式确认态
            summary = (
                f"{selected_schedule.get('date', '')} {selected_schedule.get('time', '')} "
                f"{selected_schedule.get('course_name') or '课程'} "
                f"{selected_schedule.get('teacher', '')}"
            ).strip()
            return await self._propose_booking_confirm(
                session_id, selected_schedule["id"], summary
            )

        elif state["action"] == "collecting_reschedule":
            booking_id = state.get("booking_id")
            new_schedule_id = self.intent._extract_booking_id(user_input)
            if new_schedule_id is None:
                return f"请回复有效的目标排期 ID（将把预约 #{booking_id} 改到该排期）"
            payload: dict[str, Any] = {
                "booking_id": int(booking_id or 0),
                "new_schedule_id": int(new_schedule_id),
            }
            display = await self._build_display("reschedule_booking", payload)
            self.pending_action = self._build_pending_action(
                {"action": "reschedule_booking", "payload": payload}, display=display
            )
            await self.session.set_state(
                session_id,
                {
                    "action": "confirming_write",
                    "action_name": "reschedule_booking",
                    "payload": payload,
                },
            )
            return (
                f"即将把预约 #{booking_id} 改期到排期 #{new_schedule_id}\n\n"
                f'请回复 "是" 确认改期，或 "否" 取消本次操作。'
            )

        elif state["action"] == "collecting_manage_card":
            op = state.get("op")
            card_id = self.intent._extract_booking_id(user_input)
            if card_id is None:
                op_label = "激活" if op == "activate" else "解冻"
                return f"请回复有效的会员卡 ID（要{op_label}的卡）"
            payload = {"card_id": int(card_id), "op": op}
            display = await self._build_display("manage_my_card", payload)
            self.pending_action = self._build_pending_action(
                {"action": "manage_my_card", "payload": payload}, display=display
            )
            await self.session.set_state(
                session_id,
                {
                    "action": "confirming_write",
                    "action_name": "manage_my_card",
                    "payload": payload,
                },
            )
            op_label = "激活" if op == "activate" else "解冻"
            return (
                f"即将{op_label}会员卡 #{card_id}\n\n"
                f'请回复 "是" 确认，或 "否" 取消本次操作。'
            )

        elif state["action"] == "confirming_write":
            action_name = state.get("action_name")
            confirm_payload = state.get("payload")
            if not isinstance(action_name, str) or not isinstance(confirm_payload, dict):
                await self.session.clear_state(session_id)
                return "状态异常，请重新开始"
            spec = TOOL_SPECS.get(action_name)
            if spec is None or not spec.is_write:
                await self.session.clear_state(session_id)
                return "状态异常，请重新开始"

            if user_input in CONFIRM_YES:
                try:
                    outcome = await self._call_tool(
                        trace,
                        f"tool_{action_name}_confirmed",
                        action_name,
                        confirm_payload,
                    )

                    if not outcome.ok:
                        if trace is not None:
                            trace["status"] = outcome.kind
                            trace["error"] = outcome.error_type
                        self.logger.error(
                            f"写操作失败: session={session_id}, action={action_name}, "
                            f"error_type={outcome.error_type}"
                        )
                        # 失败后清除确认态，用户可重新发起
                        await self.session.clear_state(session_id)
                        return outcome.text

                    await self.session.clear_state(session_id)

                    self.logger.info(
                        f"写操作成功（会话内确认）: session={session_id}, action={action_name}, "
                        f"user_id={self.user_id}"
                    )

                    if action_name == "create_booking":
                        return (
                            f"预约成功！\n\n"
                            f"课程：{state.get('summary') or confirm_payload.get('schedule_id')}\n"
                            f"详情：{outcome.text}\n\n"
                            f"请准时参加，如需取消请提前 2 小时告知。"
                        )
                    return f"操作成功！\n\n处理结果：{outcome.text}"

                except BusinessException as exc:
                    self._mark_error(trace, "business_error", exc)
                    self.logger.error(
                        f"写操作失败: session={session_id}, action={action_name}, "
                        f"error_type={type(exc).__name__}"
                    )
                    await self.session.clear_state(session_id)
                    return self._handle_business_error(exc)
                except Exception as exc:
                    self._mark_error(trace, "system_error", exc)
                    self.logger.error(
                        f"写操作失败: session={session_id}, action={action_name}, "
                        f"error_type={type(exc).__name__}"
                    )
                    await self.session.clear_state(session_id)
                    return self._handle_business_error(exc)

            elif user_input in CONFIRM_NO:
                self.logger.info(
                    f"用户放弃写操作: session={session_id}, action={action_name}"
                )
                await self.session.clear_state(session_id)
                return "好的，已取消操作，没有产生任何改动。"

            else:
                return (
                    f"无法识别您的回复「{user_input}」\n\n"
                    f'请回复 "是" 确认执行，或 "否" 放弃本次操作。'
                )

        elif state["action"] == "confirming_cancel":
            if user_input in CONFIRM_YES:
                booking_id = state.get("booking_id")
                if not booking_id:
                    await self.session.clear_state(session_id)
                    return "状态异常，预约 ID 丢失，请重新开始"

                try:
                    outcome = await self._call_tool(
                        trace,
                        "tool_cancel_booking",
                        "cancel_booking",
                        {"booking_id": booking_id},
                    )

                    if not outcome.ok:
                        if trace is not None:
                            trace["status"] = outcome.kind
                            trace["error"] = outcome.error_type
                        self.logger.error(
                            f"取消预约失败: session={session_id}, booking_id={booking_id}, "
                            f"error_type={outcome.error_type}"
                        )
                        await self.session.clear_state(session_id)
                        return outcome.text

                    await self.session.clear_state(session_id)

                    self.logger.info(
                        f"取消预约成功: session={session_id}, booking_id={booking_id}, "
                        f"user_id={self.user_id}"
                    )

                    return (
                        f"已成功取消预约！\n\n预约 ID：{booking_id}"
                        f"\n处理结果：{outcome.text}"
                    )

                except BusinessException as exc:
                    self._mark_error(trace, "business_error", exc)
                    self.logger.error(
                        f"取消预约失败: session={session_id}, booking_id={booking_id}, "
                        f"error_type={type(exc).__name__}"
                    )
                    await self.session.clear_state(session_id)
                    return self._handle_business_error(exc)
                except Exception as exc:
                    self._mark_error(trace, "system_error", exc)
                    self.logger.error(
                        f"取消预约失败: session={session_id}, booking_id={booking_id}, "
                        f"error_type={type(exc).__name__}"
                    )
                    await self.session.clear_state(session_id)
                    return self._handle_business_error(exc)

            elif user_input in CONFIRM_NO:
                self.logger.info(f"用户取消操作: session={session_id}, action=confirming_cancel")
                await self.session.clear_state(session_id)
                return "好的，已取消操作。您的预约保持不变。"

            else:
                return (
                    f"无法识别您的回复「{user_input}」\n\n"
                    f'请回复 "是" 确认取消，或 "否" 保留预约。'
                )

        else:
            await self.session.clear_state(session_id)
            return "状态异常，请重新开始"

    # ============================================================
    # 业务错误处理（企业级错误码体系）
    # ============================================================

    def _handle_business_error(self, error: Exception) -> str:
        """
        将业务异常转换为用户友好的提示

        设计模式：策略模式（错误关键词→处理函数映射）
        关键约束（F5.3）：友好提示不得包含原始异常字符串作为子串，防止泄露内部细节。
        """
        error_msg = str(error)

        # 按中文关键词匹配 Service 层抛出的 BusinessException 消息
        # 约束：友好提示不得包含原始异常字符串作为子串
        keyword_map = [
            ("约满", "该时段已约满\n\n您可以：\n• 回复「重新查询」查看其他时段\n• 或告诉我其他时间偏好"),
            ("已预约", "您已预约过此课程\n\n回复「我的预约」可查看已预约的课程"),
            ("余额不足", "课时余额不足\n\n请联系前台充值后再预约\n或回复「余额」查看当前课时"),
            ("扣次失败", "余额不足导致扣次失败\n\n请联系前台确认卡状态"),
            ("未找到", "未找到对应记录\n\n可能已被取消，请回复「我的预约」确认"),
            ("找不到", "未找到对应记录\n\n可能已被取消，请回复「我的预约」确认"),
            ("取消截止", "无法取消，已超过截止时间\n\n如需帮助，请联系前台处理"),
            ("不可取消", "无法取消，已超过截止时间\n\n如需帮助，请联系前台处理"),
            ("已开始", "课程已开始，无法操作\n\n您可以：\n• 回复「查排期」查看其他时段"),
            ("两周", "超出两周可预约范围\n\n您可以：\n• 回复「查排期」查看可预约的时段"),
            ("已取消", "该记录已是取消状态\n\n回复「我的预约」查看当前列表"),
            ("状态", "当前记录状态无法执行此操作\n\n请回复「我的预约」确认状态"),
            ("学员身份", "当前账号没有学员身份\n\n请使用学员账号登录后再试"),
            ("无效", "输入参数无效，请重新选择"),
        ]

        for keyword, friendly_msg in keyword_map:
            if keyword in error_msg:
                return friendly_msg

        # 兜底：不回显原始异常（防止泄露 SQL/堆栈/内部细节）
        return "操作失败，请稍后重试或联系客服"

    # ============================================================
    # 分布式锁（防止并发导致重复预约）
    # ============================================================

    async def _acquire_lock(self, lock_key: str, ttl: int | None = None) -> str | None:
        """
        获取分布式锁，成功返回本次持有的锁令牌（uuid4 hex），失败返回 None

        使用 Redis SET NX EX 命令：
        - NX = 只在 key 不存在时设置（互斥）
        - EX = 自动过期时间（防死锁）
        - value = 本次调用唯一的 uuid（不是固定 "1"）

        面试要点：
          为什么用 SET NX EX 而不是单独的 SETNX + EXPIRE？
          因为这两个操作不是原子的，如果 SETNX 成功但 EXPIRE 失败，
          锁就永远不会过期（死锁）。SET NX EX 是原子操作。

          为什么 value 必须是唯一 uuid？
          释放锁要 compare-and-delete：如果锁已超时被其他人拿到，
          固定值 "1" 会让 A 误删 B 的锁；唯一令牌才能区分持有者。

        TTL：LLM 启用时按总预算 + 5 秒余量计算，避免模型请求期间锁提前过期。
        """
        if ttl is None:
            ttl = self._lock_ttl_seconds()

        token = uuid.uuid4().hex

        if not self.session.redis:
            # 无 Redis（本地/单测）：视为已持锁，释放时同样 no-op
            return token

        try:
            acquired = await self.session.redis.set(lock_key, token, nx=True, ex=ttl)
        except Exception:
            # 保持既有行为：Redis 故障不阻断对话（fail-open），只是失去并发保护
            return token
        return token if acquired else None

    def _lock_ttl_seconds(self) -> int:
        """LLM 启用时为 max(5, 总预算秒数 + 5)，否则保持 5 秒。"""
        if not is_llm_enabled_for_tenant(self.tenant_id):
            return 5
        budget_seconds = get_settings().AI_LLM_TOTAL_BUDGET_MS // 1000
        return max(5, budget_seconds + 5)

    async def _release_lock(self, lock_key: str, token: str | None = None):
        """
        安全释放分布式锁（Lua 脚本保证原子性）

        面试要点：
          为什么不能用简单的 DEL？
          因为如果锁已过期，别的线程可能已经获取了新锁。
          此时 DEL 会误删别人的锁。

          Lua 脚本保证 GET + DEL 是原子操作：
          只有当锁的值还是自己持有的唯一令牌时才删除（compare-and-delete）。
          令牌为 None / 空时直接放弃释放，宁可等 TTL 过期也不冒险删别人的锁。
        """
        if not self.session.redis or not token:
            return

        try:
            lua_script = """
            if redis.call('get', KEYS[1]) == ARGV[1] then
                return redis.call('del', KEYS[1])
            else
                return 0
            end
            """
            await self.session.redis.eval(lua_script, 1, lock_key, token)
        except Exception:
            pass

    # ============================================================
    # 回复格式化（将 Tool 输出转为自然语言）
    # ============================================================

    def _handle_unknown(self, user_input: str) -> str:
        return (
            f"抱歉，我不太理解「{user_input}」的意思。\n"
            "您可以试试：\n"
            "• 查课程 — 搜索课程列表\n"
            "• 查排期 — 查看未来排期\n"
            "• 我的预约 — 查看预约记录\n"
            "• 余额 — 查看课时余额\n"
            "• 预约 — 预约课程\n"
            "• 取消 — 取消预约"
        )

    def _format_courses(self, raw: str) -> str:
        return f"课程查询结果：\n{raw}"

    def _format_schedules(self, raw: str) -> str:
        return f"排期查询结果：\n{raw}"

    def _format_bookings(self, raw: str) -> str:
        return f"预约记录：\n{raw}"

    def _format_balance(self, raw: str) -> str:
        return f"课时余额：\n{raw}"

    def _format_booking_result(self, raw: str) -> str:
        return raw

    def _format_cancel_result(self, raw: str) -> str:
        return raw

    def _parse_schedules(self, raw: str, data: dict | None = None) -> list[dict]:
        """
        获取结构化排期列表

        优先使用 Tool 返回的 data（机器可读、不经过文本拼接，避免字段注入）；
        仅当 data 缺失时才回退到文本解析（兼容外部 MCP 客户端 / 旧链路）。

        文本格式示例：
            "排期查询结果：\n共 3 个排期：\n- ID:5 | 2026-08-14 | 14:00-15:00 | 王老师 | 剩余:3 | 芭蕾"
        """
        import re

        if data and isinstance(data.get("schedules"), list):
            schedules: list[dict] = []
            for item in data["schedules"][:20]:
                if not isinstance(item, dict) or "id" not in item:
                    continue
                schedules.append(
                    {
                        "id": int(item["id"]),
                        "date": str(item.get("date", "待定")),
                        "time": str(item.get("time", "待定")),
                        "teacher": str(item.get("teacher", "待定")),
                        "remaining": int(item.get("remaining", 0)),
                        "course_name": str(item.get("course_name", "课程")),
                    }
                )
            return schedules

        schedules = []

        for line in raw.split("\n")[:20]:
            line = line.strip()

            if not line.startswith("- ID:"):
                continue

            match = re.search(
                r"^- ID:(\d+)\s*\|\s*(\d{4}-\d{2}-\d{2})\s*\|\s*([\d:-]+)\s*\|\s*(.+?)\s*\|\s*剩余:(\d+)"
                r"(?:\s*\|\s*(.+))?$",
                line,
            )

            if match:
                schedules.append(
                    {
                        "id": int(match.group(1)),
                        "date": match.group(2),
                        "time": match.group(3),
                        "teacher": match.group(4).strip(),
                        "remaining": int(match.group(5)),
                        "course_name": (match.group(6) or "").strip(),
                    }
                )

        return schedules

    def _format_schedule_options(self, schedules: list[dict]) -> str:
        """将排期列表格式化为选项展示给用户"""
        lines = ["找到以下排期，请回复数字选择：\n"]

        for i, s in enumerate(schedules, 1):
            course_name = s.get("course_name") or "课程"
            lines.append(
                f"  [{i}] {s['date']} {s['time']} {course_name} "
                f"{s['teacher']}（剩余{s['remaining']}个）"
            )

        lines.append('\n例如回复 "1" 或 "第1个"')

        return "\n".join(lines)

    def _parse_user_selection(self, user_input: str, max_index: int) -> int | None:
        """
        解理用户的选择，返回 1-based index 或 None

        支持格式：
          - 数字："1"、"2"、"3"
          - 中文："第1个"、"第一个"、"选二"
        """
        import re

        chinese_map = {
            "一": 1,
            "二": 2,
            "三": 3,
            "四": 4,
            "五": 5,
            "六": 6,
            "七": 7,
            "八": 8,
            "九": 9,
            "十": 10,
        }

        match = re.search(r"(\d+)|[选拿选]?(?:第)?([一二三四五六七八九十]+)[个号号]?", user_input)

        if not match:
            return None

        num_str = match.group(1) or match.group(2)

        if num_str.isdigit():
            num = int(num_str)
        else:
            num = chinese_map.get(num_str, 0)

        if 1 <= num <= max_index:
            return num

        return None
