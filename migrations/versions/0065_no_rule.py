"""gateways.no_rule: the tools that change something without a rule in the way, by the gateway's last
checkpoint. NULL: it does not say (ADR-0071).

Revision ID: 0065
Revises: 0064
Create Date: 2026-12-30 23:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0065"
down_revision: str | Sequence[str] | None = "0064"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("gateways", sa.Column("no_rule", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("gateways", "no_rule")
