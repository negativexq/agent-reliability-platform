"""environments.rollback_after_minutes: when a version that has worked is rolled back by itself (ADR-0047).

Revision ID: 0056
Revises: 0055
Create Date: 2026-12-24 17:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0056"
down_revision: str | Sequence[str] | None = "0055"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "environments", sa.Column("rollback_after_minutes", sa.Integer(), nullable=False, server_default="0")
    )


def downgrade() -> None:
    op.drop_column("environments", "rollback_after_minutes")
