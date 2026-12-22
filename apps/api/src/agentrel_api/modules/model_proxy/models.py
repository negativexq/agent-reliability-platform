from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Index, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.schema import UniqueConstraint

from agentrel_api.core.db import Base, IdMixin


class ModelProxy(IdMixin, Base):
    """One running process of `agentrel-model-proxy` and how far its records are complete."""

    __tablename__ = "model_proxies"
    __table_args__ = (UniqueConstraint("agent_id", "instance"),)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    agent_id: Mapped[UUID] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"))
    instance: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True))  # new at every start
    # the proxy adds the provider's key itself, so the agent need not have it
    holds_key: Mapped[bool] = mapped_column(Boolean)
    # the database's clock, all four
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # every request it received before this moment has been sent here
    complete_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ModelRequest(IdMixin, Base):
    """What a proxy saw of one request to a model provider: where a planted value was, never the
    value, the prompt or the answer. Immutable (DB trigger)."""

    __tablename__ = "model_requests"
    __table_args__ = (
        UniqueConstraint("agent_id", "request_id"),
        CheckConstraint("kind IN ('generation', 'other')", name="kind_valid"),
        Index("ix_model_requests_trace", "workspace_id", "trace_id"),
        Index("ix_model_requests_agent_received", "agent_id", "received_at"),
        Index(
            "ix_model_requests_found",
            "found",
            postgresql_using="gin",
            postgresql_ops={"found": "jsonb_path_ops"},
        ),
    )
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    agent_id: Mapped[UUID] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"))
    instance: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True))
    request_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True))  # the proxy's: sent twice, kept once
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # the proxy's clock
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    trace_id: Mapped[str | None] = mapped_column(String(32))
    span_id: Mapped[str | None] = mapped_column(String(16))
    kind: Mapped[str] = mapped_column(String(16))
    path: Mapped[str] = mapped_column(String(300))
    model: Mapped[str | None] = mapped_column(String(200))
    bytes: Mapped[int] = mapped_column(BigInteger)
    not_searched: Mapped[str | None] = mapped_column(String(300))  # why its content was not searched
    found: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)  # [{canary, origin, path, form}]
