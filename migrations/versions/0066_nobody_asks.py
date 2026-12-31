"""gateways.nobody_asks: the tools that take somebody's record and are not asked whose it is, while others are,
by the gateway's last checkpoint. NULL: it does not say (ADR-0073).

Revision ID: 0066
Revises: 0065
Create Date: 2026-12-31 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0066"
down_revision: str | Sequence[str] | None = "0065"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("gateways", sa.Column("nobody_asks", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("gateways", "nobody_asks")
