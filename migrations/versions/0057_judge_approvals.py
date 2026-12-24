"""test_approvals.judge_version_id: who read which version of an LLM judge (ADR-0036).

An environment that asks for approved tests asks for the judges that graded them too.

Revision ID: 0057
Revises: 0056
Create Date: 2026-12-24 23:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0057"
down_revision: str | Sequence[str] | None = "0056"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CHECK = "ck_test_approvals_one_subject"


def upgrade() -> None:
    op.add_column(
        "test_approvals",
        sa.Column(
            "judge_version_id",
            sa.UUID(),
            sa.ForeignKey("judge_versions.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    op.execute(f"ALTER TABLE test_approvals DROP CONSTRAINT {CHECK}")
    op.execute(
        f"ALTER TABLE test_approvals ADD CONSTRAINT {CHECK} "
        "CHECK (num_nonnulls(suite_id, dataset_version_id, judge_version_id) = 1)"
    )
    op.create_index("ix_test_approvals_judge", "test_approvals", ["judge_version_id", "seq"])


def downgrade() -> None:
    op.drop_index("ix_test_approvals_judge", "test_approvals")
    op.execute(f"ALTER TABLE test_approvals DROP CONSTRAINT {CHECK}")
    # rows about judges have no place in the older table; its trigger refuses a plain DELETE
    op.execute("ALTER TABLE test_approvals DISABLE TRIGGER test_approvals_immutable")
    op.execute("DELETE FROM test_approvals WHERE judge_version_id IS NOT NULL")
    op.execute("ALTER TABLE test_approvals ENABLE TRIGGER test_approvals_immutable")
    op.drop_column("test_approvals", "judge_version_id")
    op.execute(
        f"ALTER TABLE test_approvals ADD CONSTRAINT {CHECK} "
        "CHECK (num_nonnulls(suite_id, dataset_version_id) = 1)"
    )
