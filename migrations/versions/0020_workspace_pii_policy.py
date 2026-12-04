"""workspace personal-data policy

What a workspace masks on top of the built-in identifiers (card numbers, Turkish national ids,
IBANs): the pattern-only types it opts into and its own rules (`tracing/pii_policy.py`).

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-04 18:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0020"
down_revision: str | Sequence[str] | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "workspaces",
        sa.Column("pii_policy", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
    )


def downgrade() -> None:
    op.drop_column("workspaces", "pii_policy")
