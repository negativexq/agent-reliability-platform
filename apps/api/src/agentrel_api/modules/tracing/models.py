from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, Float, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from agentrel_api.core.db import Base, CreatedMixin, IdMixin

SPAN_KINDS = (
    "agent",
    "llm",
    "tool",
    "retrieval",
    "memory",
    "plan",
    "workflow",
    "approval",
    "guardrail",
    "backend",
    "internal",
)


class Trace(IdMixin, CreatedMixin, Base):
    __tablename__ = "traces"
    __table_args__ = (
        UniqueConstraint("workspace_id", "trace_id"),
        Index("ix_traces_ws_started", "workspace_id", "started_at"),
        Index("ix_traces_ws_session_started", "workspace_id", "session_id", "started_at"),
        Index("ix_traces_ws_source_created", "workspace_id", "source", "created_at"),
        Index("ix_traces_ws_created", "workspace_id", "created_at", "id"),
    )
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    trace_id: Mapped[str] = mapped_column(String(32))
    source: Mapped[str] = mapped_column(String(16))  # evaluation | ingest
    execution_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("scenario_executions.id", ondelete="SET NULL")
    )
    agent_version_id: Mapped[UUID | None] = mapped_column(ForeignKey("agent_versions.id"))
    root_name: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(16), default="unset")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    span_count: Mapped[int] = mapped_column(Integer, default=0)
    # How many ingests wrote to the trace; each span records the one it arrived in, so a paged
    # read can stay on the revision it started from (0: written before revisions existed).
    revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    # Rolled up from the spans (see tracing.usage). NULL means not reported, never zero.
    models: Mapped[list[str]] = mapped_column(JSONB, default=list)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[float | None] = mapped_column(Float)
    # The conversation and end user the trace belongs to, as the agent reported them
    # (`session.id` / `gen_ai.conversation.id`, `user.id` / `enduser.id`).
    session_id: Mapped[str | None] = mapped_column(String(200))
    user_id: Mapped[str | None] = mapped_column(String(200))
    # a keyed hash of the id, only when `user_id` is its masked form (tracing.end_users)
    user_key: Mapped[str | None] = mapped_column(String(64))


class TraceSession(IdMixin, CreatedMixin, Base):
    """One conversation: the traces that share a session id, summarized.

    Derived data, rebuilt from its traces whenever one of them changes (tracing.sessions), so
    the sessions list is a plain indexed read instead of a GROUP BY over every trace.
    """

    __tablename__ = "trace_sessions"
    __table_args__ = (
        UniqueConstraint("workspace_id", "session_id"),
        Index("ix_trace_sessions_ws_last", "workspace_id", "last_at", "id"),
    )
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    session_id: Mapped[str] = mapped_column(String(200))
    user_id: Mapped[str | None] = mapped_column(String(200))
    trace_count: Mapped[int] = mapped_column(Integer, default=0)
    error_count: Mapped[int] = mapped_column(Integer, default=0)
    first_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    models: Mapped[list[str]] = mapped_column(JSONB, default=list)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[float | None] = mapped_column(Float)


class Span(IdMixin, Base):
    __tablename__ = "spans"
    __table_args__ = (
        UniqueConstraint("workspace_id", "trace_id", "span_id"),
        Index("ix_spans_trace", "workspace_id", "trace_id", "start_time"),
        Index("ix_spans_ws_kind_start", "workspace_id", "kind", "start_time"),
    )
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    trace_id: Mapped[str] = mapped_column(String(32))
    span_id: Mapped[str] = mapped_column(String(16))
    parent_span_id: Mapped[str | None] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(16), default="internal")
    status: Mapped[str] = mapped_column(String(16), default="unset")
    start_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[float | None] = mapped_column(Float)
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    events: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    # Read from GenAI / OpenInference attributes (tracing.genai). NULL means not reported.
    model: Mapped[str | None] = mapped_column(String(200))
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[float | None] = mapped_column(Float)
    # The trace revision the span arrived in (NULL: before revisions existed, read as 0).
    ingest_revision: Mapped[int | None] = mapped_column(Integer)
