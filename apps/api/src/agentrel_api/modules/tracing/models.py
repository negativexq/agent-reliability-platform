from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, Float, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from agentrel_api.core.db import Base, CreatedMixin, IdMixin

SPAN_KINDS = ("agent", "llm", "tool", "retrieval", "approval", "guardrail", "backend", "internal")


class Trace(IdMixin, CreatedMixin, Base):
    __tablename__ = "traces"
    __table_args__ = (
        UniqueConstraint("workspace_id", "trace_id"),
        Index("ix_traces_ws_started", "workspace_id", "started_at"),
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
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    # Rolled up from the spans (see tracing.usage). NULL means not reported, never zero.
    models: Mapped[list[str]] = mapped_column(JSONB, default=list)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[float | None] = mapped_column(Float)


class Span(IdMixin, Base):
    __tablename__ = "spans"
    __table_args__ = (
        UniqueConstraint("workspace_id", "trace_id", "span_id"),
        Index("ix_spans_trace", "workspace_id", "trace_id", "start_time"),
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
