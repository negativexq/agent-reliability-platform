"""console_sessions: the console signs in with a session in an HttpOnly cookie instead of an
API key kept in the browser (ADR-0026).

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-15 10:00:00

Active "console sign-in" keys are revoked: the console no longer sends them, and a key left in
an old browser's storage would otherwise stay valid.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0034"
down_revision: str | Sequence[str] | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "console_sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column(
            "api_key_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("api_keys.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("user_agent", sa.String(300), nullable=True),
    )
    op.create_index("ix_console_sessions_workspace_id", "console_sessions", ["workspace_id"])
    op.create_index("ix_console_sessions_user_id", "console_sessions", ["user_id"])
    op.execute("UPDATE api_keys SET revoked_at = now() WHERE name = 'console sign-in' AND revoked_at IS NULL")


def downgrade() -> None:
    op.drop_table("console_sessions")
