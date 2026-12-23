"""traces.user_key: finds the traces of an end user whose id is stored masked.

Revision ID: 0042
Revises: 0041
Create Date: 2026-12-22 23:55:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0042"
down_revision: str | Sequence[str] | None = "0041"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("traces", sa.Column("user_key", sa.String(64)))


def downgrade() -> None:
    op.drop_column("traces", "user_key")
