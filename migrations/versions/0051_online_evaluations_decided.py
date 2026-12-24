"""An index in the order the regression check reads a monitor's results: it read them all before.

Revision ID: 0051
Revises: 0050
Create Date: 2026-12-24 20:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0051"
down_revision: str | Sequence[str] | None = "0050"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_online_evaluations_decided",
        "online_evaluations",
        [
            "monitor_id",
            "monitor_version",
            "agent_version_id",
            sa.text("trace_started_at DESC NULLS LAST"),
            sa.text("created_at DESC"),
        ],
    )


def downgrade() -> None:
    op.drop_index("ix_online_evaluations_decided", table_name="online_evaluations")
