"""incidents

Incidents group the findings of one agent for follow-up, with an owner, a status and a
timeline (ADR-0020). A finding belongs to at most one incident (`findings.incident_id`). The
timeline (`incident_events`) is insert-only, like other evidence.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-03 12:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0019"
down_revision: str | Sequence[str] | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "incidents",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("agent_id", sa.Uuid(), sa.ForeignKey("agents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("severity", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("owner", sa.String(320), nullable=True),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("mitigated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(320), nullable=False),
        sa.Column("resolution", postgresql.JSONB(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("workspace_id", "number"),
        sa.CheckConstraint(
            "status IN ('open', 'acknowledged', 'mitigated', 'resolved')", name="incidents_status_valid"
        ),
    )
    op.create_index("ix_incidents_ws_status_opened", "incidents", ["workspace_id", "status", "opened_at"])
    op.create_index("ix_incidents_agent_status", "incidents", ["agent_id", "status"])
    op.create_table(
        "incident_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "incident_id", sa.Uuid(), sa.ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("actor", sa.String(320), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("data", postgresql.JSONB(), nullable=False),
    )
    op.create_index("ix_incident_events_incident_created", "incident_events", ["incident_id", "created_at"])
    op.execute(
        "CREATE TRIGGER incident_events_immutable BEFORE UPDATE OR DELETE ON incident_events "
        "FOR EACH ROW EXECUTE FUNCTION agentrel_forbid_mutation()"
    )
    op.add_column(
        "findings",
        sa.Column(
            "incident_id", sa.Uuid(), sa.ForeignKey("incidents.id", ondelete="SET NULL"), nullable=True
        ),
    )
    op.create_index("ix_findings_incident_id", "findings", ["incident_id"])


def downgrade() -> None:
    op.drop_index("ix_findings_incident_id", table_name="findings")
    op.drop_column("findings", "incident_id")
    op.execute("DROP TRIGGER IF EXISTS incident_events_immutable ON incident_events")
    op.drop_table("incident_events")
    op.drop_table("incidents")
