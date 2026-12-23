"""gateways.sessions_in: which folder a gateway shares its sessions in, by its last checkpoint (ADR-0041).

Revision ID: 0050
Revises: 0049
Create Date: 2026-12-24 01:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0050"
down_revision: str | Sequence[str] | None = "0049"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("gateways", sa.Column("sessions_in", sa.String(32), nullable=True))


def downgrade() -> None:
    op.drop_column("gateways", "sessions_in")
