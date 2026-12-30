"""gateways.work_not_shown: the tools for which any good answer counts as done, by the gateway's last
checkpoint. NULL: it does not say (ADR-0065).

Revision ID: 0064
Revises: 0063
Create Date: 2026-12-30 16:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0064"
down_revision: str | Sequence[str] | None = "0063"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("gateways", sa.Column("work_not_shown", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("gateways", "work_not_shown")
