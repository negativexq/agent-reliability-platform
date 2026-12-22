"""policy_approvals: who read which policy version (ADR-0035); environments can require it.

Existing environments keep what they have: any policy is accepted until an admin asks for approval.

Revision ID: 0044
Revises: 0043
Create Date: 2026-12-23 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0044"
down_revision: str | Sequence[str] | None = "0043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "policy_approvals",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "policy_version_id",
            sa.UUID(),
            sa.ForeignKey("policy_versions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "workspace_id", sa.UUID(), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("digest", sa.String(80), nullable=False),
        sa.Column("verdict", sa.String(16), nullable=False),
        sa.Column("reviewer", sa.String(320), nullable=False),
        sa.Column("comment", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("verdict IN ('approve', 'withdraw')", name="ck_policy_approvals_verdict_valid"),
    )
    op.create_index("ix_policy_approvals_version_seq", "policy_approvals", ["policy_version_id", "seq"])
    op.execute(  # agentrel_forbid_mutation() comes from 0001
        "CREATE TRIGGER policy_approvals_immutable BEFORE UPDATE OR DELETE ON policy_approvals "
        "FOR EACH ROW EXECUTE FUNCTION agentrel_forbid_mutation()"
    )
    op.add_column(
        "environments",
        sa.Column("require_approved_policy", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("environments", "require_approved_policy")
    op.drop_table("policy_approvals")
