"""gateways.boundary: whether the agent can go around the gateway, by the last try of it (ADR-0045).

Revision ID: 0053
Revises: 0052
Create Date: 2026-12-24 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0053"
down_revision: str | Sequence[str] | None = "0052"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("gateways", sa.Column("boundary", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("gateways", "boundary")
