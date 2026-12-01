"""Online evaluation of production traces (Phase 6, §30).

A monitor runs deterministic checks on a sample of the traces an agent reports in production.
Each checked trace leaves an immutable result (evidence). Results feed two detectors: a
critical check that fails opens a finding at once (§4.3: critical failures are never averaged
away), and a failure rate clearly above the one before it opens a regression finding.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from agentrel_api.core.db import Base, CreatedMixin, IdMixin, utcnow

FINDING_KINDS = ("critical_violation", "failure_rate_regression")
FINDING_STATUSES = ("open", "acknowledged", "resolved")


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
    # Scenario-style assertions, limited to checks a trace alone can answer (ONLINE_EVALUATORS).
    assertions: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    severity: Mapped[str] = mapped_column(String(16), default="high")  # for checks that name none
    # Regression detection: the newest `window_size` decided results against the
    # `baseline_size` before them; a finding needs `min_increase` more failures and
    # non-overlapping 95% Wilson intervals.
    window_size: Mapped[int] = mapped_column(Integer, default=50)
    baseline_size: Mapped[int] = mapped_column(Integer, default=200)
    min_increase: Mapped[float] = mapped_column(Float, default=0.1)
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
    )
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    monitor_id: Mapped[UUID] = mapped_column(ForeignKey("monitors.id", ondelete="CASCADE"))
    agent_id: Mapped[UUID] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(32))
    key: Mapped[str] = mapped_column(String(100))  # the failing control, or "failure_rate"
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
