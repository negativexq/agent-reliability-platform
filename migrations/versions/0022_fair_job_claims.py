"""fair job claims

Partial indexes on queued jobs for `queue.claim`: the global order (priority, run_after) and the
order inside a workspace, so a long backlog is read through an index instead of being sorted on
every claim, and the workspaces waiting at a priority can be listed from the index alone.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-04 22:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022"
down_revision: str | Sequence[str] | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

QUEUED = sa.text("status = 'queued'")


def upgrade() -> None:
    op.create_index("ix_jobs_queued_order", "jobs", ["priority", "run_after"], postgresql_where=QUEUED)
    op.create_index(
        "ix_jobs_queued_workspace", "jobs", ["priority", "workspace_id", "run_after"], postgresql_where=QUEUED
    )


def downgrade() -> None:
    op.drop_index("ix_jobs_queued_workspace", table_name="jobs")
    op.drop_index("ix_jobs_queued_order", table_name="jobs")
