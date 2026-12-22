"""canary_scans: what `agentrel canary scan --record` found in the logs of a run.

Revision ID: 0037
Revises: 0036
Create Date: 2026-12-22 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0037"
down_revision: str | Sequence[str] | None = "0036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "canary_scans",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("evaluation_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("sources", postgresql.JSONB, nullable=False),
        sa.Column("lines", sa.BigInteger, nullable=False),
        sa.Column("found", postgresql.JSONB, nullable=False),
        sa.Column("found_total", sa.Integer, nullable=False),
        sa.Column("created_by", sa.String(320), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_canary_scans_run_id", "canary_scans", ["run_id"])
    op.execute(  # agentrel_forbid_mutation() comes from 0001
        "CREATE TRIGGER canary_scans_immutable BEFORE UPDATE OR DELETE ON canary_scans "
        "FOR EACH ROW EXECUTE FUNCTION agentrel_forbid_mutation()"
    )


def downgrade() -> None:
    op.drop_table("canary_scans")
