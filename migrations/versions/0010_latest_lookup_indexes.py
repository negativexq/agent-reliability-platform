"""latest lookup indexes

Two lookups read far more rows than they return once a workspace has a few thousand runs:

- the latest run of an agent (fleet summaries, security retests) sorted every run of the
  agent's versions to keep one; walking (agent_version_id, created_at) newest first stops at
  the first match;
- the overview's latest critical failures scanned every evaluation result.

Plain composite indexes, not partial ones: the filters are bound parameters, and a generic
plan cannot prove a partial index's predicate.

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-30 18:00:00

"""

from collections.abc import Sequence

from alembic import op

revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_runs_version_created", "evaluation_runs", ["agent_version_id", "created_at"])
    op.create_index(
        "ix_results_ws_status_severity_created",
        "evaluation_results",
        ["workspace_id", "status", "severity", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_results_ws_status_severity_created", table_name="evaluation_results")
    op.drop_index("ix_runs_version_created", table_name="evaluation_runs")
