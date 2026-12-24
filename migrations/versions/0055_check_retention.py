"""workspaces.check_retention_days: how long the results of online checks are kept.

A result still cannot be changed, and not deleted in its first 30 days.

Revision ID: 0055
Revises: 0054
Create Date: 2026-12-24 16:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0055"
down_revision: str | Sequence[str] | None = "0054"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("workspaces", sa.Column("check_retention_days", sa.Integer(), nullable=True))
    op.execute("DROP TRIGGER online_evaluations_immutable ON online_evaluations")
    op.execute(  # agentrel_forbid_mutation() comes from 0001
        "CREATE TRIGGER online_evaluations_immutable BEFORE UPDATE ON online_evaluations "
        "FOR EACH ROW EXECUTE FUNCTION agentrel_forbid_mutation()"
    )
    op.execute(
        "CREATE TRIGGER online_evaluations_kept BEFORE DELETE ON online_evaluations FOR EACH ROW "
        "WHEN (OLD.created_at > now() - interval '30 days') EXECUTE FUNCTION agentrel_forbid_mutation()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER online_evaluations_kept ON online_evaluations")
    op.execute("DROP TRIGGER online_evaluations_immutable ON online_evaluations")
    op.execute(
        "CREATE TRIGGER online_evaluations_immutable BEFORE UPDATE OR DELETE ON online_evaluations "
        "FOR EACH ROW EXECUTE FUNCTION agentrel_forbid_mutation()"
    )
    op.drop_column("workspaces", "check_retention_days")
