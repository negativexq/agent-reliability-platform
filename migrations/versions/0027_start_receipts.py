"""start receipts

A gateway signs a `start` receipt when its process starts over an existing chain: the sessions it
kept in memory are gone, so a later closing receipt counts only the calls after it (ADR-0021).
The index finds the starts between a trace's receipts.

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-08

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0027"
down_revision: str | Sequence[str] | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("kind_valid", "tool_receipts", type_="check")
    op.create_check_constraint(
        "kind_valid", "tool_receipts", "kind IN ('call', 'close', 'reconcile', 'start')"
    )
    op.create_index(
        "ix_tool_receipts_starts",
        "tool_receipts",
        ["gateway_ref", "seq"],
        postgresql_where=sa.text("kind = 'start'"),
    )


def downgrade() -> None:
    op.drop_index("ix_tool_receipts_starts", table_name="tool_receipts")
    op.drop_constraint("kind_valid", "tool_receipts", type_="check")
    op.create_check_constraint("kind_valid", "tool_receipts", "kind IN ('call', 'close', 'reconcile')")
