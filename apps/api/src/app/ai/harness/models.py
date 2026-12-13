"""Tool 执行记录模型。

每次 Tool 调用落一条记录：先写 running，执行完再更新终态。
表结构服务于 Day08「工具调用状态管理」与后续执行链路追踪。
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, DateTime, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.base_model import Base, TenantMixin, TimestampMixin


class ToolExecutionStatus:
    """执行状态常量（与 ToolOutcome.kind 对齐）。"""

    RUNNING = "running"
    SUCCESS = "success"
    BUSINESS_ERROR = "business_error"
    SYSTEM_ERROR = "system_error"


class ToolExecution(Base, TenantMixin, TimestampMixin):
    """一次 Tool 调用的持久化记录。"""

    __tablename__ = "tool_executions"
    __table_args__ = (
        Index("ix_tool_executions_session_created", "session_id", "created_at"),
        Index("ix_tool_executions_tool_created", "tool_name", "created_at"),
        Index("ix_tool_executions_status", "status"),
        {"comment": "AI Tool 执行审计记录"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    execution_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        nullable=False,
        unique=True,
        default=uuid4,
        comment="单次执行唯一标识，用于跨日志关联",
    )
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    session_id: Mapped[str] = mapped_column(String(64), nullable=False)
    tool_name: Mapped[str] = mapped_column(String(50), nullable=False)
    arguments: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, comment="调用参数（已由 Tool 层校验）"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=ToolExecutionStatus.RUNNING
    )
    result_text: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="脱敏后的结果摘要，最多保留 2000 字符"
    )
    result_data: Mapped[dict | None] = mapped_column(
        JSONB, nullable=True, comment="机器可读结果，供只读 Tool 复用"
    )
    error_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    def __repr__(self) -> str:  # pragma: no cover - 调试辅助
        return (
            f"<ToolExecution {self.execution_id} {self.tool_name} "
            f"status={self.status}>"
        )


__all__ = ["ToolExecution", "ToolExecutionStatus"]
