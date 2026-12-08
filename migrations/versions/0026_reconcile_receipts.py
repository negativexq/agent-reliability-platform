"""reconcile receipts

A gateway signs a `reconcile` receipt when the system of record tells it what became of a call
it signed as of unknown outcome (ADR-0021 §4). Indexes find a call's reconcile receipts and the
calls of unknown outcome the gateway sweep looks for.

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-08

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0026"
down_revision: str | Sequence[str] | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("tool_receipts", "kind", type_=sa.String(16), existing_type=sa.String(8))
    op.drop_constraint("kind_valid", "tool_receipts", type_="check")
    op.create_check_constraint("kind_valid", "tool_receipts", "kind IN ('call', 'close', 'reconcile')")
    op.create_index(
        "ix_tool_receipts_reconciles",
        "tool_receipts",
        ["gateway_ref", sa.text("(payload ->> 'reconciles')")],
        postgresql_where=sa.text("kind = 'reconcile'"),
    )
    op.create_index(
        "ix_tool_receipts_unknown",
        "tool_receipts",
        ["gateway_ref", "seq"],
        postgresql_where=sa.text("kind = 'call' AND (payload -> 'upstream' ->> 'unknown') = 'true'"),
    )


def downgrade() -> None:
    op.drop_index("ix_tool_receipts_unknown", table_name="tool_receipts")
    op.drop_index("ix_tool_receipts_reconciles", table_name="tool_receipts")
    op.drop_constraint("kind_valid", "tool_receipts", type_="check")
    op.create_check_constraint("kind_valid", "tool_receipts", "kind IN ('call', 'close')")
    op.alter_column("tool_receipts", "kind", type_=sa.String(8), existing_type=sa.String(16))
