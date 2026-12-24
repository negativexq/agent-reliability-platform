"""Indexes in the order the console lists traces and a monitor's results, and one of the rechecks.

Revision ID: 0052
Revises: 0051
Create Date: 2026-12-24 22:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0052"
down_revision: str | Sequence[str] | None = "0051"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EVALUATIONS = "online_evaluations"


def upgrade() -> None:
    op.create_index("ix_traces_ws_created", "traces", ["workspace_id", "created_at", "id"])
    op.create_index("ix_online_evaluations_monitor_created", EVALUATIONS, ["monitor_id", "created_at", "id"])
    op.create_index(
        "ix_online_evaluations_not_passed",
        EVALUATIONS,
        ["monitor_id", "status", "created_at", "id"],
        postgresql_where=sa.text("status <> 'passed'"),
    )
    op.create_index(
        "ix_online_evaluations_rechecks",
        EVALUATIONS,
        ["monitor_id", "trace_id", "revision"],
        postgresql_where=sa.text("revision > 1"),
    )


def downgrade() -> None:
    for name in ("rechecks", "not_passed", "monitor_created"):
        op.drop_index(f"ix_online_evaluations_{name}", table_name=EVALUATIONS)
    op.drop_index("ix_traces_ws_created", table_name="traces")
