"""test_approvals: who read which tests (ADR-0036); environments can require it.

Existing environments keep what they have: any tests are accepted until an admin asks for approval. Who
changed a suite before this is taken from the audit log, so nobody can approve their own old change.

Revision ID: 0045
Revises: 0044
Create Date: 2026-12-23 18:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0045"
down_revision: str | Sequence[str] | None = "0044"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _ref(name: str, target: str, nullable: bool) -> sa.Column:
    return sa.Column(name, sa.UUID(), sa.ForeignKey(target, ondelete="CASCADE"), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "test_approvals",
        sa.Column("id", sa.UUID(), primary_key=True),
        _ref("suite_id", "test_suites.id", True),
        _ref("dataset_version_id", "dataset_versions.id", True),
        _ref("workspace_id", "workspaces.id", False),
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("verdict", sa.String(16), nullable=False),
        sa.Column("digest", sa.String(80), nullable=False),
        sa.Column("content", postgresql.JSONB(), nullable=False),
        sa.Column("actor", sa.String(320), nullable=False),
        sa.Column("comment", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "verdict IN ('change', 'approve', 'withdraw')", name="ck_test_approvals_verdict_valid"
        ),
        sa.CheckConstraint(
            "num_nonnulls(suite_id, dataset_version_id) = 1", name="ck_test_approvals_one_subject"
        ),
    )
    op.create_index("ix_test_approvals_suite", "test_approvals", ["suite_id", "digest", "seq"])
    op.create_index("ix_test_approvals_dataset", "test_approvals", ["dataset_version_id", "seq"])
    op.execute(
        "INSERT INTO test_approvals "
        "(id, suite_id, workspace_id, verdict, digest, content, actor, comment, created_at) "
        "SELECT gen_random_uuid(), s.id, s.workspace_id, 'change', '', '[]'::jsonb, e.actor, '', "
        "max(e.created_at) FROM test_suites s JOIN audit_events e ON e.workspace_id = s.workspace_id "
        "AND e.resource_type = 'test_suite' AND e.resource_id = s.id::text "
        "AND e.action IN ('test_suite.create', 'test_suite.update') "
        "GROUP BY s.id, s.workspace_id, e.actor ORDER BY max(e.created_at)"
    )
    op.execute(  # agentrel_forbid_mutation() comes from 0001
        "CREATE TRIGGER test_approvals_immutable BEFORE UPDATE OR DELETE ON test_approvals "
        "FOR EACH ROW EXECUTE FUNCTION agentrel_forbid_mutation()"
    )
    op.add_column(
        "environments",
        sa.Column("require_approved_tests", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("environments", "require_approved_tests")
    op.drop_table("test_approvals")
