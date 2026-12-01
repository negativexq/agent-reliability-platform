"""alert delivery

Channels (webhook, Slack, e-mail), the rules that route events to them, and one delivery row
per (event, channel) written in the transaction that raised the event (ADR-0019).

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-02 10:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0016"
down_revision: str | Sequence[str] | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB()


def _ws() -> sa.Column:
    return sa.Column("workspace_id", UUID, sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)


def _stamps() -> list[sa.Column]:
    return [
        sa.Column("created_by", sa.String(200), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "alert_channels",
        sa.Column("id", UUID, primary_key=True),
        _ws(),
        sa.Column("slug", sa.String(64), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("config", JSONB, nullable=False, server_default="{}"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        *_stamps(),
        sa.UniqueConstraint("workspace_id", "slug"),
        sa.CheckConstraint("kind IN ('webhook', 'slack', 'email')", name="alert_channel_kind_valid"),
    )
    op.create_table(
        "alert_rules",
        sa.Column("id", UUID, primary_key=True),
        _ws(),
        sa.Column("channel_id", UUID, sa.ForeignKey("alert_channels.id", ondelete="CASCADE"), nullable=False),
        sa.Column("slug", sa.String(64), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("events", JSONB, nullable=False, server_default="[]"),
        sa.Column("min_severity", sa.String(16), nullable=False, server_default="high"),
        sa.Column("agent_ids", JSONB, nullable=False, server_default="[]"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        *_stamps(),
        sa.UniqueConstraint("workspace_id", "slug"),
    )
    op.create_index("ix_alert_rules_channel_id", "alert_rules", ["channel_id"])
    op.create_table(
        "alert_deliveries",
        sa.Column("id", UUID, primary_key=True),
        _ws(),
        sa.Column("channel_id", UUID, sa.ForeignKey("alert_channels.id", ondelete="CASCADE"), nullable=False),
        sa.Column("rule_id", UUID, sa.ForeignKey("alert_rules.id", ondelete="SET NULL")),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("event_id", sa.String(200), nullable=False),
        sa.Column("resource_type", sa.String(64), nullable=False),
        sa.Column("resource_id", sa.String(64), nullable=False),
        sa.Column("severity", sa.String(16)),
        sa.Column("payload", JSONB, nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text()),
        sa.Column("response_status", sa.Integer()),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("channel_id", "event_id"),
        sa.CheckConstraint("status IN ('queued', 'sent', 'failed')", name="alert_delivery_status_valid"),
    )
    op.create_index("ix_alert_deliveries_ws_created", "alert_deliveries", ["workspace_id", "created_at"])


def downgrade() -> None:
    op.drop_table("alert_deliveries")
    op.drop_table("alert_rules")
    op.drop_table("alert_channels")
