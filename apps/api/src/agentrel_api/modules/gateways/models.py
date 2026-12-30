"""Tool gateways, their signing keys and the receipts they send (ADR-0021).

Receipts, checkpoints and chain events are insert-only (DB trigger, ADR-0005). The gateway row
holds the chain's verified head, which ingest moves forward under a row lock.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from agentrel_api.core.db import Base, CreatedMixin, IdMixin, utcnow

CUSTODY = ("file", "kms", "tee")
CHAIN_EVENTS = ("conflict", "link_mismatch", "checkpoint_mismatch")
ATTESTATION = ("verified", "bad_signature", "unknown_key", "malformed")


class Gateway(IdMixin, CreatedMixin, Base):
    __tablename__ = "gateways"
    __table_args__ = (UniqueConstraint("workspace_id", "name"),)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(64))  # `gateway_id` inside its receipts
    agent_id: Mapped[UUID] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"))
    description: Mapped[str] = mapped_column(String(500), default="")
    # another process of the same gateway, with a key and a chain of its own (ADR-0041)
    copy_of: Mapped[UUID | None] = mapped_column(ForeignKey("gateways.id", ondelete="CASCADE"), index=True)
    created_by: Mapped[str] = mapped_column(String(320))
    # receipts 1..verified_seq are all present and each links to the one before
    verified_seq: Mapped[int] = mapped_column(Integer, default=0)
    verified_digest: Mapped[str | None] = mapped_column(String(71))
    max_seq: Mapped[int] = mapped_column(Integer, default=0)
    checkpoint_seq: Mapped[int | None] = mapped_column(Integer)
    checkpoint_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checkpoint_received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # MCP tools that are not as pinned, by the last checkpoint: {tool: [part, ...]} (ADR-0039)
    tools_changed: Mapped[dict[str, list[str]]] = mapped_column(JSONB, default=dict, server_default="{}")
    # the folder it shares its sessions in, by the last checkpoint; NULL: it named none (ADR-0041)
    sessions_in: Mapped[str | None] = mapped_column(String(32))
    # whether the agent can go around it, by the last try: `receipts.BoundaryResult`. NULL: never tried
    # (ADR-0045)
    boundary: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # the stop of its agent it holds, by the last checkpoint: `receipts.StopHeld` (ADR-0056)
    stopped: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # the totals of its policy and how much of each is used, by the last checkpoint: [`receipts.TotalHeld`]
    # (ADR-0059)
    totals: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    # the tools for which any good answer counts as done, by the last checkpoint: `receipts.WorkNotShown`,
    # with empty lists when there are none. NULL: the gateway does not say (ADR-0065)
    work_not_shown: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    # the tools that change something without a rule in the way, by the last checkpoint: `receipts.NoRule`.
    # NULL: the gateway does not say (ADR-0071)
    no_rule: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    # the tools that take somebody's record and are not asked whose it is, while others are, by the last
    # checkpoint: `receipts.NobodyAsks`. NULL: the gateway does not say (ADR-0073)
    nobody_asks: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))


class AgentStop(IdMixin, CreatedMixin, Base):
    """A person stopped an agent: its gateways refuse every call until `ended_at` (ADR-0056)."""

    __tablename__ = "agent_stops"
    __table_args__ = (
        Index("ix_agent_stops_agent_id", "agent_id", "created_at"),
        Index("uq_agent_stops_active", "agent_id", unique=True, postgresql_where=text("ended_at IS NULL")),
    )
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    agent_id: Mapped[UUID] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"))
    reason: Mapped[str] = mapped_column(String(500))
    stopped_by: Mapped[str] = mapped_column(String(320))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_by: Mapped[str | None] = mapped_column(String(320))
    ended_reason: Mapped[str | None] = mapped_column(String(500))


class GatewayKey(IdMixin, CreatedMixin, Base):
    """A gateway's public key. `custody` is the operator's declaration of where the private key is
    kept; the platform cannot check it."""

    __tablename__ = "gateway_keys"
    __table_args__ = (
        UniqueConstraint("workspace_id", "key_id"),
        CheckConstraint("algorithm = 'ed25519'", name="algorithm_valid"),
        CheckConstraint(f"custody IN {CUSTODY}", name="custody_valid"),
    )
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    gateway_ref: Mapped[UUID] = mapped_column(ForeignKey("gateways.id", ondelete="CASCADE"), index=True)
    key_id: Mapped[str] = mapped_column(String(128))
    algorithm: Mapped[str] = mapped_column(String(16), default="ed25519")
    public_key: Mapped[str] = mapped_column(String(64))
    custody: Mapped[str] = mapped_column(String(8))
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_by: Mapped[str | None] = mapped_column(String(320))


class UpstreamKey(IdMixin, CreatedMixin, Base):
    """The public key of an upstream behind a gateway that signs what it did (ADR-0021 §2).
    `tools` limits it to the gateway's routes it serves; empty means any."""

    __tablename__ = "gateway_upstream_keys"
    __table_args__ = (UniqueConstraint("gateway_ref", "key_id"),)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    gateway_ref: Mapped[UUID] = mapped_column(ForeignKey("gateways.id", ondelete="CASCADE"), index=True)
    key_id: Mapped[str] = mapped_column(String(128))
    public_key: Mapped[str] = mapped_column(String(64))
    tools: Mapped[list] = mapped_column(JSONB, default=list)
    created_by: Mapped[str] = mapped_column(String(320))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ToolReceipt(IdMixin, Base):
    __tablename__ = "tool_receipts"
    __table_args__ = (
        CheckConstraint(f"attestation IS NULL OR attestation IN {ATTESTATION}", name="attestation_valid"),
        UniqueConstraint("gateway_ref", "seq"),
        UniqueConstraint("gateway_ref", "receipt_id"),
        CheckConstraint("kind IN ('call', 'close', 'reconcile', 'start')", name="kind_valid"),
        Index("ix_tool_receipts_execution", "workspace_id", "execution_id"),
        Index("ix_tool_receipts_trace", "workspace_id", "trace_id"),
        Index(
            "ix_tool_receipts_reconciles",
            "gateway_ref",
            text("(payload ->> 'reconciles')"),
            postgresql_where=text("kind = 'reconcile'"),
        ),
        Index("ix_tool_receipts_starts", "gateway_ref", "seq", postgresql_where=text("kind = 'start'")),
        Index(
            "ix_tool_receipts_unknown",
            "gateway_ref",
            "seq",
            postgresql_where=text("kind = 'call' AND (payload -> 'upstream' ->> 'unknown') = 'true'"),
        ),
    )
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    gateway_ref: Mapped[UUID] = mapped_column(ForeignKey("gateways.id", ondelete="CASCADE"))
    receipt_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True))
    seq: Mapped[int] = mapped_column(Integer)
    prev: Mapped[str | None] = mapped_column(String(71))
    digest: Mapped[str] = mapped_column(String(71))
    key_id: Mapped[str] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(16))  # call | close | reconcile | start
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # the gateway's clock
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    mode: Mapped[str | None] = mapped_column(String(16))
    tool: Mapped[str | None] = mapped_column(String(128))
    decision: Mapped[str | None] = mapped_column(String(32))
    execution_id: Mapped[str | None] = mapped_column(String(256))
    trace_id: Mapped[str | None] = mapped_column(String(256))
    tool_call_id: Mapped[str | None] = mapped_column(String(256))
    # the upstream's signature over its result, checked as the receipt arrived (None: none sent)
    attestation: Mapped[str | None] = mapped_column(String(16))
    envelope: Mapped[dict] = mapped_column(JSONB)  # as received: the signed bytes are in it
    payload: Mapped[dict] = mapped_column(JSONB)


class GatewayCheckpoint(IdMixin, Base):
    __tablename__ = "gateway_checkpoints"
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    gateway_ref: Mapped[UUID] = mapped_column(ForeignKey("gateways.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    digest: Mapped[str | None] = mapped_column(String(71))
    key_id: Mapped[str] = mapped_column(String(128))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    envelope: Mapped[dict] = mapped_column(JSONB)


class ChainEvent(IdMixin, CreatedMixin, Base):
    """Something in a gateway's chain that a correct gateway never produces."""

    __tablename__ = "gateway_chain_events"
    __table_args__ = (CheckConstraint(f"kind IN {CHAIN_EVENTS}", name="kind_valid"),)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    gateway_ref: Mapped[UUID] = mapped_column(ForeignKey("gateways.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    seq: Mapped[int] = mapped_column(Integer)
    detail: Mapped[dict] = mapped_column(JSONB, default=dict)
