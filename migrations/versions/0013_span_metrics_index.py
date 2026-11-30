"""span metrics index

Model and tool metrics read a workspace's LLM or tool spans over a time window.

Revision ID: 0013
Revises: 0012
Create Date: 2026-11-30 23:30:00

"""

from collections.abc import Sequence

from alembic import op

revision: str = "0013"
down_revision: str | Sequence[str] | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_spans_ws_kind_start", "spans", ["workspace_id", "kind", "start_time"])


def downgrade() -> None:
    op.drop_index("ix_spans_ws_kind_start", table_name="spans")
