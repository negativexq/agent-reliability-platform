"""agent_stops: who stopped an agent, why, and who let it go on. gateways.stopped: the stop a gateway said it
holds, by its last checkpoint (ADR-0056).

Revision ID: 0060
Revises: 0059
Create Date: 2026-12-29 21:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision: str = "0060"
down_revision: str | Sequence[str] | None = "0059"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "agent_stops",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("workspace_id", UUID(as_uuid=True), nullable=False),
        sa.Column("agent_id", UUID(as_uuid=True), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("stopped_by", sa.String(320), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_by", sa.String(320), nullable=True),
        sa.Column("ended_reason", sa.String(500), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_stops")),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_agent_stops_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["agent_id"], ["agents.id"], name=op.f("fk_agent_stops_agent_id_agents"), ondelete="CASCADE"
        ),
    )
    op.create_index("ix_agent_stops_agent_id", "agent_stops", ["agent_id", "created_at"])
    # one at a time: the second person to press the button finds the first one's
    op.create_index(
        "uq_agent_stops_active",
        "agent_stops",
        ["agent_id"],
        unique=True,
        postgresql_where=sa.text("ended_at IS NULL"),
    )
    op.add_column("gateways", sa.Column("stopped", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("gateways", "stopped")
    op.drop_table("agent_stops")
