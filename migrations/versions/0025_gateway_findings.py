"""gateway findings

A finding's source is a monitor or a tool gateway: chain events, receipt gaps past their grace
period and missing checkpoints open findings of the gateway (ADR-0021 stage 4).

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-05

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025"
down_revision: str | Sequence[str] | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("findings", sa.Column("gateway_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        "findings_gateway_id_fkey", "findings", "gateways", ["gateway_id"], ["id"], ondelete="CASCADE"
    )
    op.create_index("ix_findings_gateway_id", "findings", ["gateway_id"])
    op.alter_column("findings", "monitor_id", nullable=True)
    op.create_check_constraint("one_source", "findings", "(monitor_id IS NULL) <> (gateway_id IS NULL)")
    op.create_index(
        "uq_findings_live_gateway",
        "findings",
        ["gateway_id", "kind", "key"],
        unique=True,
        postgresql_where=sa.text("status <> 'resolved' AND gateway_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.execute("DELETE FROM findings WHERE gateway_id IS NOT NULL")
    op.drop_index("uq_findings_live_gateway", table_name="findings")
    op.drop_constraint("one_source", "findings", type_="check")
    op.alter_column("findings", "monitor_id", nullable=False)
    op.drop_index("ix_findings_gateway_id", table_name="findings")
    op.drop_constraint("findings_gateway_id_fkey", "findings", type_="foreignkey")
    op.drop_column("findings", "gateway_id")
