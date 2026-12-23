"""findings of an agent itself: a honey record was seen, with no monitor or gateway (ADR-0038).

Revision ID: 0047
Revises: 0046
Create Date: 2026-12-23 21:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0047"
down_revision: str | Sequence[str] | None = "0046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("one_source", "findings", type_="check")
    op.create_check_constraint("one_source", "findings", "monitor_id IS NULL OR gateway_id IS NULL")
    op.create_index(
        "uq_findings_live_agent",
        "findings",
        ["agent_id", "kind", "key"],
        unique=True,
        postgresql_where=sa.text("status <> 'resolved' AND monitor_id IS NULL AND gateway_id IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_findings_live_agent", table_name="findings")
    op.drop_constraint("one_source", "findings", type_="check")
    # the older schema has no place for them; the alerts and the audit log keep that they were opened
    op.execute("DELETE FROM findings WHERE monitor_id IS NULL AND gateway_id IS NULL")
    op.create_check_constraint("one_source", "findings", "(monitor_id IS NULL) <> (gateway_id IS NULL)")
