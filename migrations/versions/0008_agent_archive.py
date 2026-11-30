"""archive agents

Agent versions are insert-only (ADR-0005), so an agent that has versions cannot be deleted;
archiving takes it out of lists and pickers while its history stays intact.

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-30 10:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | Sequence[str] | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("agents", sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("agents", "archived_at")
