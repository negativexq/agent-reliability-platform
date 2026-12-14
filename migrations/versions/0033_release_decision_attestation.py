"""release_decisions.attestation: the decision signed as an in-toto statement in a DSSE
envelope (ADR-0025), so it can be checked where the platform cannot be asked.

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-14 12:00:00

Decisions recorded before this have none (NULL), and never get one: signing them now would
date their evidence after the fact.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0033"
down_revision: str | Sequence[str] | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("release_decisions", sa.Column("attestation", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("release_decisions", "attestation")
