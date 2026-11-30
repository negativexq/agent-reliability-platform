"""run kind flags

Whether a run injects faults or contains security scenarios is known when it starts (from its
scenarios and fault overlay). Storing it lets Chaos Lab and Security filter runs in SQL
instead of reading the latest N runs and filtering in the browser.

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-30 12:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | Sequence[str] | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "evaluation_runs", sa.Column("has_faults", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    op.add_column(
        "evaluation_runs", sa.Column("has_security", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    # Existing runs: derive the flags from the case snapshots their executions recorded.
    op.execute(
        """
        UPDATE evaluation_runs r SET
          has_faults = r.mode = 'chaos' OR EXISTS (
            SELECT 1 FROM scenario_executions e
            WHERE e.run_id = r.id AND jsonb_typeof(e.case_snapshot -> 'faults') = 'array'
              AND jsonb_array_length(e.case_snapshot -> 'faults') > 0),
          has_security = EXISTS (
            SELECT 1 FROM scenario_executions e
            WHERE e.run_id = r.id AND jsonb_typeof(e.case_snapshot -> 'security') = 'object')
        """
    )
    op.create_index(
        "ix_runs_ws_faults_created",
        "evaluation_runs",
        ["workspace_id", "created_at"],
        postgresql_where=sa.text("has_faults"),
    )
    op.create_index(
        "ix_runs_ws_security_created",
        "evaluation_runs",
        ["workspace_id", "created_at"],
        postgresql_where=sa.text("has_security"),
    )


def downgrade() -> None:
    op.drop_index("ix_runs_ws_security_created", table_name="evaluation_runs")
    op.drop_index("ix_runs_ws_faults_created", table_name="evaluation_runs")
    op.drop_column("evaluation_runs", "has_security")
    op.drop_column("evaluation_runs", "has_faults")
