"""monitors.max_failure_rate: the share of checked traces that may fail (ADR-0053).

Revision ID: 0059
Revises: 0058
Create Date: 2026-12-29 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0059"
down_revision: str | Sequence[str] | None = "0058"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("monitors", sa.Column("max_failure_rate", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("monitors", "max_failure_rate")
