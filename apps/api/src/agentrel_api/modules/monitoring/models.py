"""Online evaluation of production traces (Phase 6, §30).

A monitor runs deterministic checks on a sample of the traces an agent reports in production.
Each checked trace leaves an immutable result (evidence). Results feed two detectors: a
critical check that fails opens a finding at once (§4.3: critical failures are never averaged
away), and a failure rate clearly above the one before it opens a regression finding.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from agentrel_api.core.db import Base, CreatedMixin, IdMixin, utcnow

# the ten from `chain_event` on come from a tool gateway's receipts (ADR-0021 stage 4)
FINDING_KINDS = (
    "critical_violation",
    "failure_rate_regression",
    "chain_event",
    "receipt_gap",
    "checkpoint_missing",
    "outcome_unknown",
    "tool_changed",
    "sessions_not_shared",
    "bypass_possible",
    "total_reached",
    "no_longer_done",
    "half_done",  # the tool says changed, the record that decides says not (ADR-0066)
    "error_budget",  # more traces fail than the monitor allows (ADR-0053)
    "honey_record",  # of the agent itself, with no monitor or gateway (ADR-0038)
    "approved_unread",  # the same: approved faster than it can be read (ADR-0060)
    "model_changed",  # the same: a model answers that the version was not tested with (ADR-0061)
)
FINDING_STATUSES = ("open", "acknowledged", "resolved")
INCIDENT_STATUSES = ("open", "acknowledged", "mitigated", "resolved")


class Monitor(IdMixin, CreatedMixin, Base):
    __tablename__ = "monitors"
    __table_args__ = (UniqueConstraint("workspace_id", "slug"),)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    agent_id: Mapped[UUID] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"), index=True)
    slug: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # Share of the agent's traces that are checked, decided by a hash of the trace id so the
    # same trace is always in or out of the sample.
    sample_rate: Mapped[float] = mapped_column(Float)
    # Traces whose root span name matches one of these patterns (fnmatch, e.g. "* /health*")
    # are not checked: health and readiness probes say nothing about the agent.
    ignore_roots: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    # Scenario-style assertions, limited to checks a trace alone can answer (ONLINE_EVALUATORS).
    assertions: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    severity: Mapped[str] = mapped_column(String(16), default="high")  # for checks that name none
    # Regression detection: the newest `window_size` decided results against the
    # `baseline_size` before them; a finding needs `min_increase` more failures and
    # non-overlapping 95% Wilson intervals.
    window_size: Mapped[int] = mapped_column(Integer, default=50)
    baseline_size: Mapped[int] = mapped_column(Integer, default=200)
    min_increase: Mapped[float] = mapped_column(Float, default=0.1)
    # The share of checked traces that may fail (ADR-0053); null: no error budget.
    max_failure_rate: Mapped[float | None] = mapped_column(Float)
    version: Mapped[int] = mapped_column(Integer, default=1)  # bumped whenever the checks change
    created_by: Mapped[str] = mapped_column(String(200), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class OnlineEvaluation(IdMixin, CreatedMixin, Base):
    """One sampled trace checked by one monitor version. Immutable evidence (ADR-0005).

    A trace that grows after it was checked (late spans) gets a new revision; the newest
    revision of a monitor and trace is the one that counts."""

    __tablename__ = "online_evaluations"
    __table_args__ = (
        UniqueConstraint("monitor_id", "trace_id", "revision", name="uq_online_evaluations_revision"),
        Index("ix_online_evaluations_monitor_started", "monitor_id", "trace_started_at"),
        Index("ix_online_evaluations_ws_trace", "workspace_id", "trace_id"),
        # the newest results of an agent version, in the order the regression check reads them
        Index(
            "ix_online_evaluations_decided",
            "monitor_id",
            "monitor_version",
            "agent_version_id",
            text("trace_started_at DESC NULLS LAST"),
            text("created_at DESC"),
        ),
        # what the console lists, newest first: all of them, and those that did not pass, which are few
        Index("ix_online_evaluations_monitor_created", "monitor_id", "created_at", "id"),
        Index(
            "ix_online_evaluations_not_passed",
            "monitor_id",
            "status",
            "created_at",
            "id",
            postgresql_where=text("status <> 'passed'"),
        ),
        # traces checked again: the few rows that can replace another one
        Index(
            "ix_online_evaluations_rechecks",
            "monitor_id",
            "trace_id",
            "revision",
            postgresql_where=text("revision > 1"),
        ),
    )
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    monitor_id: Mapped[UUID] = mapped_column(ForeignKey("monitors.id", ondelete="CASCADE"))
    monitor_version: Mapped[int] = mapped_column(Integer)
    trace_id: Mapped[str] = mapped_column(String(32))
    agent_version_id: Mapped[UUID | None] = mapped_column(ForeignKey("agent_versions.id"))
    trace_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16))  # passed | failed | inconclusive | error
    checks: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    span_count: Mapped[int] = mapped_column(Integer, default=0)  # spans the check saw
    trace_complete: Mapped[bool] = mapped_column(Boolean, default=True)


class Finding(IdMixin, CreatedMixin, Base):
    """Something production evidence says needs a person: open until someone resolves it."""

    __tablename__ = "findings"
    __table_args__ = (
        Index("ix_findings_ws_status_seen", "workspace_id", "status", "last_seen_at"),
        # one live finding per monitor, kind and key: new evidence updates it
        Index(
            "uq_findings_live",
            "monitor_id",
            "kind",
            "key",
            unique=True,
            postgresql_where="status <> 'resolved'",
        ),
        Index(
            "uq_findings_live_gateway",
            "gateway_id",
            "kind",
            "key",
            unique=True,
            postgresql_where="status <> 'resolved' AND gateway_id IS NOT NULL",
        ),
        Index(
            "uq_findings_live_agent",
            "agent_id",
            "kind",
            "key",
            unique=True,
            postgresql_where="status <> 'resolved' AND monitor_id IS NULL AND gateway_id IS NULL",
        ),
        CheckConstraint("monitor_id IS NULL OR gateway_id IS NULL", name="one_source"),
    )
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    # where it comes from: a monitor's checks of traces, a tool gateway's receipt chain, or neither
    monitor_id: Mapped[UUID | None] = mapped_column(ForeignKey("monitors.id", ondelete="CASCADE"))
    gateway_id: Mapped[UUID | None] = mapped_column(ForeignKey("gateways.id", ondelete="CASCADE"), index=True)
    agent_id: Mapped[UUID] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(32))
    key: Mapped[str] = mapped_column(
        String(100)
    )  # the failing control; "version:<id>" / "drift:<id>" for a rate; "fast" / "slow" for a budget
    title: Mapped[str] = mapped_column(String(300))
    severity: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="open")
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    occurrences: Mapped[int] = mapped_column(Integer, default=1)
    trace_ids: Mapped[list[str]] = mapped_column(JSONB, default=list)  # newest first, at most 20
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    resolution: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # the incident it is part of (ADR-0020); a finding belongs to at most one
    incident_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("incidents.id", ondelete="SET NULL"), index=True
    )


class AnsweringModel(IdMixin, Base):
    """A model an agent version asked in production, and the one that answered (ADR-0061). "" where the
    trace did not say. What answered in its tests is read from their traces."""

    __tablename__ = "answering_models"
    __table_args__ = (UniqueConstraint("agent_version_id", "asked", "answered"),)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    agent_version_id: Mapped[UUID] = mapped_column(ForeignKey("agent_versions.id", ondelete="CASCADE"))
    asked: Mapped[str] = mapped_column(String(200))
    answered: Mapped[str] = mapped_column(String(200))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # to within an hour
    trace_id: Mapped[str] = mapped_column(String(32))  # the first one


class Incident(IdMixin, CreatedMixin, Base):
    """Findings of one agent grouped for follow-up, with an owner and a status (ADR-0020)."""

    __tablename__ = "incidents"
    __table_args__ = (
        UniqueConstraint("workspace_id", "number"),
        Index("ix_incidents_ws_status_opened", "workspace_id", "status", "opened_at"),
        Index("ix_incidents_agent_status", "agent_id", "status"),
    )
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    number: Mapped[int] = mapped_column(Integer)  # INC-<number>, per workspace
    agent_id: Mapped[UUID] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(300))
    summary: Mapped[str] = mapped_column(Text, default="")
    severity: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="open")
    owner: Mapped[str | None] = mapped_column(String(320))  # e-mail of a workspace member
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    mitigated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(String(320), default="system")
    resolution: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class IncidentEvent(IdMixin, CreatedMixin, Base):
    """One line of an incident's timeline. Insert-only (immutability trigger, ADR-0005)."""

    __tablename__ = "incident_events"
    __table_args__ = (Index("ix_incident_events_incident_created", "incident_id", "created_at"),)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    incident_id: Mapped[UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"))
    actor: Mapped[str] = mapped_column(String(320))  # an e-mail, or "system"
    kind: Mapped[str] = mapped_column(String(32))
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
