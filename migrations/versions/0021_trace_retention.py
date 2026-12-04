"""trace retention

How many days a workspace keeps its production traces (`traces.source = 'ingest'`), their
spans and session summaries; NULL keeps them until they are deleted. Evaluation traces, check
results and findings are evidence and are not expired (`tracing/retention.py`).

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-04 20:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021"
down_revision: str | Sequence[str] | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("workspaces", sa.Column("trace_retention_days", sa.Integer(), nullable=True))
    op.create_check_constraint(
        "ck_workspaces_trace_retention_days",
        "workspaces",
        "trace_retention_days IS NULL OR trace_retention_days BETWEEN 7 AND 3650",
    )
    # the sweep finds expired production traces by when they were stored
    op.create_index("ix_traces_ws_source_created", "traces", ["workspace_id", "source", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_traces_ws_source_created", table_name="traces")
    op.drop_constraint("ck_workspaces_trace_retention_days", "workspaces", type_="check")
    op.drop_column("workspaces", "trace_retention_days")
