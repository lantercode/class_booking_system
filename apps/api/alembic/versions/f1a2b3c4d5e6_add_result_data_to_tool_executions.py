"""add_result_data_to_tool_executions

为只读 Tool 的结果复用补充机器可读字段。
- result_data：ToolOutcome.data 原样落库，复用时可重建完整 ToolOutcome
- 旧记录该列为 NULL，不影响历史数据

Revision ID: f1a2b3c4d5e6
Revises: e9f8a7b6c5d4
Create Date: 2026-12-07

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "f1a2b3c4d5e6"
down_revision: str | Sequence[str] | None = "e9f8a7b6c5d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tool_executions",
        sa.Column(
            "result_data",
            postgresql.JSONB(),
            nullable=True,
            comment="机器可读结果，供只读 Tool 复用",
        ),
    )


def downgrade() -> None:
    op.drop_column("tool_executions", "result_data")
