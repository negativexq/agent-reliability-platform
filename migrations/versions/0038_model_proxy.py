"""model_proxies and model_requests: what a proxy in front of the model provider saw (ADR-0030).

Revision ID: 0038
Revises: 0037
Create Date: 2026-12-22 18:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0038"
down_revision: str | Sequence[str] | None = "0037"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)


def _owner() -> list[sa.Column]:
    return [
        sa.Column("id", UUID, primary_key=True),
        sa.Column("workspace_id", UUID, sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("agent_id", UUID, sa.ForeignKey("agents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("instance", UUID, nullable=False),
    ]


def upgrade() -> None:
    at = sa.DateTime(timezone=True)
    op.create_table(
        "model_proxies",
        *_owner(),
        sa.Column("holds_key", sa.Boolean, nullable=False),
        sa.Column("started_at", at, server_default=sa.func.now(), nullable=False),
        sa.Column("seen_at", at, nullable=False),
        sa.Column("complete_to", at),
        sa.Column("closed_at", at),
        sa.UniqueConstraint("agent_id", "instance"),
    )
    op.create_table(
        "model_requests",
        *_owner(),
        sa.Column("request_id", UUID, nullable=False),
        sa.Column("sent_at", at, nullable=False),
        sa.Column("received_at", at, server_default=sa.func.now(), nullable=False),
        sa.Column("trace_id", sa.String(32)),
        sa.Column("span_id", sa.String(16)),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("path", sa.String(300), nullable=False),
        sa.Column("model", sa.String(200)),
        sa.Column("bytes", sa.BigInteger, nullable=False),
        sa.Column("not_searched", sa.String(300)),
        sa.Column("found", postgresql.JSONB, nullable=False),
        sa.UniqueConstraint("agent_id", "request_id"),
        sa.CheckConstraint("kind IN ('generation', 'other')", name="kind_valid"),
    )
    op.create_index("ix_model_requests_trace", "model_requests", ["workspace_id", "trace_id"])
    op.create_index("ix_model_requests_agent_received", "model_requests", ["agent_id", "received_at"])
    op.create_index(
        "ix_model_requests_found",
        "model_requests",
        ["found"],
        postgresql_using="gin",
        postgresql_ops={"found": "jsonb_path_ops"},
    )
    op.execute(  # agentrel_forbid_mutation() comes from 0001
        "CREATE TRIGGER model_requests_immutable BEFORE UPDATE OR DELETE ON model_requests "
        "FOR EACH ROW EXECUTE FUNCTION agentrel_forbid_mutation()"
    )


def downgrade() -> None:
    op.drop_table("model_requests")
    op.drop_table("model_proxies")
