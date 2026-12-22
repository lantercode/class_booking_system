"""Tool 执行记录器。

设计约束：
- **尽力而为**：记录失败只写日志，绝不影响 Tool 的业务结果。
- **独立事务**：使用独立会话，不与请求事务共享，避免审计写入拖垮主流程。
- **参数由调用方提供**：状态映射由 Runtime 决定，记录器只负责落库。
- **单一记录器**：Tool 执行（``tool_executions``）与写操作审计（``audit_logs``，
  复用 ``notification.service.record_audit``）都由本记录器承担，不新增第二套记录器/表。
  两者共用 ``AI_TOOL_AUDIT_ENABLED`` 开关（生产默认开启，仅测试环境关闭以避免写库）。
"""

import logging
from collections.abc import Callable
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.models import ToolExecution
from app.ai.harness.redaction import redact_data, redact_text
from app.ai.harness.repository import ToolExecutionRepository
from app.core.config import get_settings
from app.core.database import SessionLocal
from app.modules.notification.service import record_audit

logger = logging.getLogger(__name__)

MAX_RESULT_CHARS = 2000


class ToolExecutionRecorder:
    """记录 Tool 调用的开始与结束。"""

    def __init__(
        self,
        session_factory: Callable[[], AsyncSession] = SessionLocal,
        repository: ToolExecutionRepository | None = None,
        enabled: bool | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._repo = repository or ToolExecutionRepository()
        self._enabled = (
            enabled if enabled is not None else get_settings().AI_TOOL_AUDIT_ENABLED
        )

    async def start_or_reuse(
        self,
        *,
        tenant_id: int,
        user_id: int,
        session_id: str,
        tool_name: str,
        arguments: dict,
    ) -> tuple[str | None, ToolExecution | None]:
        """先查可复用结果；未命中再写 running。

        返回 ``(execution_id, cached)``：
        - 命中：``(None, 历史记录)``，调用方直接用缓存结果，不再执行 Tool；
        - 未命中：``(execution_id, None)``，调用方继续执行并在结束后回写。
        """
        if not self._enabled:
            return None, None

        try:
            async with self._session_factory() as db:
                cached = await self._repo.find_reusable(
                    db,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    session_id=session_id,
                    tool_name=tool_name,
                    arguments=arguments,
                )
            if cached is not None:
                return None, cached
        except Exception:
            logger.exception(
                "Tool 复用查询失败，降级为重新执行: tool=%s session=%s",
                tool_name,
                session_id,
            )

        execution_id = await self.start(
            tenant_id=tenant_id,
            user_id=user_id,
            session_id=session_id,
            tool_name=tool_name,
            arguments=arguments,
        )
        return execution_id, None

    async def start(
        self,
        *,
        tenant_id: int,
        user_id: int,
        session_id: str,
        tool_name: str,
        arguments: dict,
    ) -> str | None:
        """写入 running 记录；返回 execution_id，失败返回 None。"""
        if not self._enabled:
            return None
        try:
            async with self._session_factory() as db:
                row = await self._repo.create_running(
                    db,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    session_id=session_id,
                    tool_name=tool_name,
                    arguments=arguments,
                )
                await db.commit()
                return str(row.execution_id)
        except Exception:
            logger.exception(
                "Tool 执行记录写入失败（start）: tool=%s session=%s",
                tool_name,
                session_id,
            )
            return None

    async def finish(
        self,
        *,
        tenant_id: int,
        execution_id: str | None,
        status: str,
        result_text: str | None,
        result_data: dict | None,
        error_type: str | None,
        latency_ms: int,
    ) -> None:
        """回写终态；任何异常都吞掉，保证不影响业务。

        落库前统一脱敏（A-4）：result_text 中的手机号与 result_data 中的姓名字段
        只保留脱敏形式，避免 PII 原文明文长期留存在 ``tool_executions``。
        """
        if not self._enabled or execution_id is None:
            return
        try:
            async with self._session_factory() as db:
                await self._repo.finish(
                    db,
                    tenant_id=tenant_id,
                    execution_id=UUID(execution_id),
                    status=status,
                    result_text=(redact_text(result_text) or "")[:MAX_RESULT_CHARS] or None,
                    result_data=redact_data(result_data),
                    error_type=error_type,
                    latency_ms=latency_ms,
                )
                await db.commit()
        except Exception:
            logger.exception(
                "Tool 执行记录回写失败（finish）: execution_id=%s status=%s",
                execution_id,
                status,
            )

    async def record_write_audit(
        self,
        *,
        tenant_id: int,
        user_id: int,
        tool_name: str,
        arguments: dict,
        status: str,
        result_text: str | None,
        error_type: str | None,
        confirmation_source: str,
    ) -> None:
        """写操作执行审计（``audit_logs``）。

        复用 ``notification.service.record_audit``，与 HTTP 确认接口使用同一张表、
        同一套字段，保证「LLM 确认卡」与「规则链会话内确认」两条路径审计口径一致。
        记录必须含 tenant_id / user_id / action（工具名）/ 成功状态。
        """
        if not self._enabled:
            return
        try:
            async with self._session_factory() as db:
                await record_audit(
                    db,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    action=f"ai.{tool_name}",
                    target_type=tool_name,
                    payload={
                        "params": arguments,
                        "result_kind": status,
                        "success": status == "success",
                        "error_type": error_type,
                        "confirmation_source": confirmation_source,
                        "reply": (redact_text(result_text) or "")[:MAX_RESULT_CHARS] or None,
                    },
                )
                await db.commit()
        except Exception:
            logger.exception(
                "写操作审计写入失败: tool=%s tenant=%s user=%s",
                tool_name,
                tenant_id,
                user_id,
            )


__all__ = ["ToolExecutionRecorder", "MAX_RESULT_CHARS"]
