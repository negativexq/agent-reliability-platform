"""monitors skip probe traces (ignore_roots)

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-10 10:00:00

Existing monitors keep checking every trace (an empty list); new ones get the API's defaults.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0030"
down_revision: str | Sequence[str] | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "monitors",
        sa.Column(
            "ignore_roots", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"
        ),
    )


def downgrade() -> None:
    op.drop_column("monitors", "ignore_roots")
