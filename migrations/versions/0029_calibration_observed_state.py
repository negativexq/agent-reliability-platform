"""calibration item observed state and request context (judge-v2)

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-09 23:30:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0029"
down_revision: str | Sequence[str] | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for column in ("observed_state", "request_context"):
        op.add_column(
            "calibration_items", sa.Column(column, postgresql.JSONB(astext_type=sa.Text()), nullable=True)
        )


def downgrade() -> None:
    op.drop_column("calibration_items", "request_context")
    op.drop_column("calibration_items", "observed_state")
