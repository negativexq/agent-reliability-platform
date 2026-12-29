"""gateways.totals: how much of each total of its policy is used, by the gateway's last checkpoint (ADR-0059).

Revision ID: 0061
Revises: 0060
Create Date: 2026-12-29 23:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0061"
down_revision: str | Sequence[str] | None = "0060"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("gateways", sa.Column("totals", JSONB(), nullable=False, server_default="[]"))


def downgrade() -> None:
    op.drop_column("gateways", "totals")
