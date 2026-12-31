"""calibration_items.looked_up: what the agent had looked up when it gave the labelled answer, so that a judge
is measured on what it is shown in a run. NULL: the item was added before (ADR-0074).

Revision ID: 0067
Revises: 0066
Create Date: 2026-12-31 18:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0067"
down_revision: str | Sequence[str] | None = "0066"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("calibration_items", sa.Column("looked_up", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("calibration_items", "looked_up")
