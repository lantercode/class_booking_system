"""Tool 执行记录的数据访问层。"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.models import ToolExecution, ToolExecutionStatus

# 写操作永不跨请求复用；新增写 Tool 时必须同步维护此集合
WRITE_TOOLS = frozenset({"create_booking", "cancel_booking", "reschedule_booking", "manage_my_card"})

# 只有结果稳定的只读 Tool 才允许复用；用户私有且易变的数据不复用
REUSABLE_TOOLS = frozenset({"query_courses", "query_schedules"})


class ToolExecutionRepository:
    """只做数据访问，不承载重试/降级等业务决策。"""

    async def create_running(
        self,
        db: AsyncSession,
        *,
        tenant_id: int,
        user_id: int,
        session_id: str,
        tool_name: str,
        arguments: dict,
    ) -> ToolExecution:
        row = ToolExecution(
            tenant_id=tenant_id,
            user_id=user_id,
            session_id=session_id,
            tool_name=tool_name,
            arguments=arguments,
            status=ToolExecutionStatus.RUNNING,
        )
        db.add(row)
        await db.flush()
        return row

    async def finish(
        self,
        db: AsyncSession,
        *,
        tenant_id: int,
        execution_id: UUID,
        status: str,
        result_text: str | None,
        result_data: dict | None,
        error_type: str | None,
        latency_ms: int,
    ) -> None:
        await db.execute(
            update(ToolExecution)
            .where(
                ToolExecution.execution_id == execution_id,
                ToolExecution.tenant_id == tenant_id,
            )
            .values(
                status=status,
                result_text=result_text,
                result_data=result_data,
                error_type=error_type,
                latency_ms=latency_ms,
                finished_at=datetime.now(UTC),
            )
        )

    async def get_by_execution_id(
        self, db: AsyncSession, *, tenant_id: int, execution_id: UUID
    ) -> ToolExecution | None:
        result = await db.execute(
            select(ToolExecution).where(
                ToolExecution.execution_id == execution_id,
                ToolExecution.tenant_id == tenant_id,
            )
        )
        return result.scalar_one_or_none()

    async def find_reusable(
        self,
        db: AsyncSession,
        *,
        tenant_id: int,
        user_id: int,
        session_id: str,
        tool_name: str,
        arguments: dict,
        window_seconds: int = 30,
    ) -> ToolExecution | None:
        """查找可复用的历史执行记录。

        复用规则：
        1. 只有 ``status=success`` 才复用；``running`` 必须重新发起或拒绝，
           否则会掩盖并发中的执行。
        2. 参数按 JSONB 等值比较，键顺序不影响判定。
        3. 只有 ``REUSABLE_TOOLS`` 白名单内的只读 Tool 才复用；写操作和
           用户私有易变数据直接返回 ``None``，避免返回过期结果。
        4. 只看时间窗口内的记录，过期结果需要重新获取。
        """
        if tool_name not in REUSABLE_TOOLS:
            return None

        cutoff = datetime.now(UTC) - timedelta(seconds=window_seconds)
        stmt = (
            select(ToolExecution)
            .where(
                ToolExecution.tenant_id == tenant_id,
                ToolExecution.user_id == user_id,
                ToolExecution.session_id == session_id,
                ToolExecution.tool_name == tool_name,
                ToolExecution.status == ToolExecutionStatus.SUCCESS,
                ToolExecution.arguments == arguments,
                ToolExecution.created_at >= cutoff,
            )
            .order_by(ToolExecution.created_at.desc())
            .limit(1)
        )
        result = await db.execute(stmt)
        return result.scalar_one_or_none()


__all__ = ["ToolExecutionRepository"]
