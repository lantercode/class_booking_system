"""create_tool_executions_table

Tool 执行审计表：记录每次 Tool 调用的参数、状态、耗时与脱敏结果。
- unique(execution_id)：单次执行唯一标识
- (session_id, created_at)：按会话回溯调用链
- (tool_name, created_at)：按工具统计成功率/耗时
- status：running / success / business_error / system_error

Revision ID: e9f8a7b6c5d4
Revises: c9d0e1f2a3b4
Create Date: 2026-12-07

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "e9f8a7b6c5d4"
down_revision: str | Sequence[str] | None = "c9d0e1f2a3b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "tool_executions",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger(),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("execution_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("session_id", sa.String(length=64), nullable=False),
        sa.Column("tool_name", sa.String(length=50), nullable=False),
        sa.Column("arguments", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="running"),
        sa.Column("result_text", sa.Text(), nullable=True),
        sa.Column("error_type", sa.String(length=64), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.UniqueConstraint("execution_id", name="uq_tool_executions_execution_id"),
        comment="AI Tool 执行审计记录",
    )
    op.create_index("ix_tool_executions_tenant_id", "tool_executions", ["tenant_id"])
    op.create_index("ix_tool_executions_user_id", "tool_executions", ["user_id"])
    op.create_index("ix_tool_executions_status", "tool_executions", ["status"])
    op.create_index(
        "ix_tool_executions_session_created",
        "tool_executions",
        ["session_id", "created_at"],
    )
    op.create_index(
        "ix_tool_executions_tool_created",
        "tool_executions",
        ["tool_name", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_tool_executions_tool_created", table_name="tool_executions")
    op.drop_index("ix_tool_executions_session_created", table_name="tool_executions")
    op.drop_index("ix_tool_executions_status", table_name="tool_executions")
    op.drop_index("ix_tool_executions_user_id", table_name="tool_executions")
    op.drop_index("ix_tool_executions_tenant_id", table_name="tool_executions")
    op.drop_table("tool_executions")
