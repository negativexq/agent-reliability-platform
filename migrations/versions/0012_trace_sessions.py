"""trace sessions

Traces carry the conversation (session) and end user the agent reported, and each session
gets a summary row: turns, errors, first and last activity, tokens and cost. Existing traces
are filled from their stored spans.

Revision ID: 0012
Revises: 0011
Create Date: 2026-11-30 22:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0012"
down_revision: str | Sequence[str] | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Same precedence as tracing.sessions.SESSION_KEYS / USER_KEYS.
_SESSION = "COALESCE(s.attributes->>'session.id', s.attributes->>'gen_ai.conversation.id')"
_USER = "COALESCE(s.attributes->>'user.id', s.attributes->>'enduser.id')"


def upgrade() -> None:
    op.add_column("traces", sa.Column("session_id", sa.String(200)))
    op.add_column("traces", sa.Column("user_id", sa.String(200)))
    op.create_index("ix_traces_ws_session_started", "traces", ["workspace_id", "session_id", "started_at"])
    op.create_table(
        "trace_sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("session_id", sa.String(200), nullable=False),
        sa.Column("user_id", sa.String(200)),
        sa.Column("trace_count", sa.Integer(), nullable=False),
        sa.Column("error_count", sa.Integer(), nullable=False),
        sa.Column("first_at", sa.DateTime(timezone=True)),
        sa.Column("last_at", sa.DateTime(timezone=True)),
        sa.Column("models", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("input_tokens", sa.Integer()),
        sa.Column("output_tokens", sa.Integer()),
        sa.Column("cost_usd", sa.Float()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("workspace_id", "session_id"),
    )
    op.create_index("ix_trace_sessions_ws_last", "trace_sessions", ["workspace_id", "last_at", "id"])

    # Backfill: the first span (by start time) that names a session / user decides.
    for col, expr in (("session_id", _SESSION), ("user_id", _USER)):
        # Column names and expressions are the constants above, not input.
        op.execute(
            f"""
            UPDATE traces t SET {col} = left(x.v, 200)
            FROM (
              SELECT DISTINCT ON (s.workspace_id, s.trace_id) s.workspace_id, s.trace_id, {expr} AS v
              FROM spans s WHERE {expr} IS NOT NULL
              ORDER BY s.workspace_id, s.trace_id, s.start_time
            ) x
            WHERE t.workspace_id = x.workspace_id AND t.trace_id = x.trace_id
            """  # noqa: S608
        )
    op.execute(
        """
        INSERT INTO trace_sessions (id, workspace_id, session_id, user_id, trace_count, error_count,
                                    first_at, last_at, models, input_tokens, output_tokens, cost_usd,
                                    created_at)
        SELECT gen_random_uuid(), workspace_id, session_id,
               (array_agg(user_id ORDER BY started_at DESC) FILTER (WHERE user_id IS NOT NULL))[1],
               count(*), count(*) FILTER (WHERE status = 'error'),
               min(started_at), max(coalesce(ended_at, started_at)),
               coalesce((SELECT jsonb_agg(DISTINCT m ORDER BY m) FROM traces t2,
                         jsonb_array_elements_text(t2.models) m
                         WHERE t2.workspace_id = t.workspace_id AND t2.session_id = t.session_id), '[]'),
               sum(input_tokens), sum(output_tokens),
               CASE WHEN bool_and(cost_usd IS NOT NULL) THEN sum(cost_usd) END,
               now()
        FROM traces t WHERE session_id IS NOT NULL
        GROUP BY workspace_id, session_id
        """
    )


def downgrade() -> None:
    op.drop_index("ix_trace_sessions_ws_last", table_name="trace_sessions")
    op.drop_table("trace_sessions")
    op.drop_index("ix_traces_ws_session_started", table_name="traces")
    op.drop_column("traces", "user_id")
    op.drop_column("traces", "session_id")
