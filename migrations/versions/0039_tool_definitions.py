"""model_tool_sets and run_tool_sets: the tool definitions an agent offers its model (ADR-0031).

Revision ID: 0039
Revises: 0038
Create Date: 2026-12-22 20:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0039"
down_revision: str | Sequence[str] | None = "0038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)


def _ref(name: str, table: str, **kw) -> sa.Column:
    return sa.Column(name, UUID, sa.ForeignKey(f"{table}.id", ondelete="CASCADE"), nullable=False, **kw)


def _first_seen() -> sa.Column:
    return sa.Column("first_seen_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.add_column("model_requests", sa.Column("tool_set", sa.String(64)))
    op.create_table(
        "model_tool_sets",
        sa.Column("id", UUID, primary_key=True),
        _ref("workspace_id", "workspaces"),
        _ref("agent_id", "agents"),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("tools", postgresql.JSONB, nullable=False),
        _first_seen(),
        sa.UniqueConstraint("agent_id", "digest"),
    )
    op.create_table(
        "run_tool_sets",
        _ref("run_id", "evaluation_runs", primary_key=True),
        sa.Column("digest", sa.String(64), primary_key=True),
        _ref("agent_version_id", "agent_versions"),
        _first_seen(),
    )
    op.create_index("ix_run_tool_sets_version", "run_tool_sets", ["agent_version_id"])
    for table in ("model_tool_sets", "run_tool_sets"):
        op.execute(  # agentrel_forbid_mutation() comes from 0001
            f"CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION agentrel_forbid_mutation()"
        )


def downgrade() -> None:
    op.drop_table("run_tool_sets")
    op.drop_table("model_tool_sets")
    op.drop_column("model_requests", "tool_set")
