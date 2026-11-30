"""online evaluation

Monitors check a sample of an agent's production traces; each checked trace leaves an
immutable result, and detectors open findings for critical failures and failure-rate
regressions.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-01 10:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0014"
down_revision: str | Sequence[str] | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB()


def _ws() -> sa.Column:
    return sa.Column("workspace_id", UUID, sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)


def upgrade() -> None:
    op.create_table(
        "monitors",
        sa.Column("id", UUID, primary_key=True),
        _ws(),
        sa.Column("agent_id", UUID, sa.ForeignKey("agents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("slug", sa.String(64), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("sample_rate", sa.Float(), nullable=False),
        sa.Column("assertions", JSONB, nullable=False),
        sa.Column("severity", sa.String(16), nullable=False, server_default="high"),
        sa.Column("window_size", sa.Integer(), nullable=False, server_default="50"),
        sa.Column("baseline_size", sa.Integer(), nullable=False, server_default="200"),
        sa.Column("min_increase", sa.Float(), nullable=False, server_default="0.1"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_by", sa.String(200), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("workspace_id", "slug"),
        sa.CheckConstraint("sample_rate > 0 AND sample_rate <= 1", name="sample_rate_valid"),
    )
    op.create_index("ix_monitors_agent_id", "monitors", ["agent_id"])

    op.create_table(
        "online_evaluations",
        sa.Column("id", UUID, primary_key=True),
        _ws(),
        sa.Column("monitor_id", UUID, sa.ForeignKey("monitors.id", ondelete="CASCADE"), nullable=False),
        sa.Column("monitor_version", sa.Integer(), nullable=False),
        sa.Column("trace_id", sa.String(32), nullable=False),
        sa.Column("agent_version_id", UUID, sa.ForeignKey("agent_versions.id")),
        sa.Column("trace_started_at", sa.DateTime(timezone=True)),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("checks", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("monitor_id", "trace_id"),
    )
    op.create_index(
        "ix_online_evaluations_monitor_started", "online_evaluations", ["monitor_id", "trace_started_at"]
    )
    op.create_index("ix_online_evaluations_ws_trace", "online_evaluations", ["workspace_id", "trace_id"])
    # Evidence is insert-only (ADR-0005); the function comes from 0001.
    op.execute(
        "CREATE TRIGGER online_evaluations_immutable BEFORE UPDATE OR DELETE ON online_evaluations "
        "FOR EACH ROW EXECUTE FUNCTION agentrel_forbid_mutation()"
    )

    op.create_table(
        "findings",
        sa.Column("id", UUID, primary_key=True),
        _ws(),
        sa.Column("monitor_id", UUID, sa.ForeignKey("monitors.id", ondelete="CASCADE"), nullable=False),
        sa.Column("agent_id", UUID, sa.ForeignKey("agents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("key", sa.String(100), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("severity", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="open"),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("occurrences", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("trace_ids", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("evidence", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("resolution", JSONB),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('open', 'acknowledged', 'resolved')", name="finding_status_valid"),
    )
    op.create_index("ix_findings_ws_status_seen", "findings", ["workspace_id", "status", "last_seen_at"])
    op.create_index(
        "uq_findings_live",
        "findings",
        ["monitor_id", "kind", "key"],
        unique=True,
        postgresql_where=sa.text("status <> 'resolved'"),
    )


def downgrade() -> None:
    op.drop_table("findings")
    op.execute("DROP TRIGGER IF EXISTS online_evaluations_immutable ON online_evaluations")
    op.drop_table("online_evaluations")
    op.drop_table("monitors")
