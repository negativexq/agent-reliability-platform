"""artifact_withdrawals: somebody took back what was decided about an artifact (ADR-0037).

Revision ID: 0046
Revises: 0045
Create Date: 2026-12-23 20:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0046"
down_revision: str | Sequence[str] | None = "0045"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "artifact_withdrawals",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "workspace_id", sa.UUID(), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("artifact_digest", sa.String(80), nullable=False),
        sa.Column("actor", sa.String(320), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_artifact_withdrawals_artifact", "artifact_withdrawals", ["workspace_id", "artifact_digest", "seq"]
    )
    op.execute(  # agentrel_forbid_mutation() comes from 0001
        "CREATE TRIGGER artifact_withdrawals_immutable BEFORE UPDATE OR DELETE ON artifact_withdrawals "
        "FOR EACH ROW EXECUTE FUNCTION agentrel_forbid_mutation()"
    )


def downgrade() -> None:
    op.drop_table("artifact_withdrawals")
