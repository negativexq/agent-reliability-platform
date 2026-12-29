"""approval_requests: how long the person had for a decision at most, and how many words were new to them (ADR-0060).

Revision ID: 0062
Revises: 0061
Create Date: 2026-12-29 23:50:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0062"
down_revision: str | Sequence[str] | None = "0061"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "approval_requests"


def upgrade() -> None:
    # empty for what was decided before: nobody noted it, so nothing is said about it
    op.add_column(TABLE, sa.Column("had_ms", sa.BigInteger()))
    op.add_column(TABLE, sa.Column("new_words", sa.Integer()))
    op.create_index("ix_approval_requests_person", TABLE, ["workspace_id", "decided_by", "decided_at"])
    op.create_index("ix_approval_requests_decided", TABLE, ["workspace_id", "decided_at"])


def downgrade() -> None:
    op.drop_index("ix_approval_requests_decided", table_name=TABLE)
    op.drop_index("ix_approval_requests_person", table_name=TABLE)
    op.drop_column(TABLE, "new_words")
    op.drop_column(TABLE, "had_ms")
