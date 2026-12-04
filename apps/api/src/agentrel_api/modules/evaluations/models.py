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

from agentrel_api.core.db import Base, CreatedMixin, IdMixin

RUN_STATUSES = ("queued", "running", "completed", "failed", "cancelling", "cancelled")
EXEC_STATUSES = ("queued", "running", "passed", "failed", "error", "inconclusive", "cancelled")
EXEC_TERMINAL = ("passed", "failed", "error", "inconclusive", "cancelled")
RESULT_STATUSES = ("PASS", "FAIL", "ERROR", "SKIPPED", "INCONCLUSIVE", "PENDING_REVIEW")


class EvaluationRun(IdMixin, CreatedMixin, Base):
    __tablename__ = "evaluation_runs"
    __table_args__ = (
        CheckConstraint(f"status IN {RUN_STATUSES}", name="status_valid"),
        Index("ix_runs_ws_created", "workspace_id", "created_at"),
        Index("ix_runs_version_created", "agent_version_id", "created_at"),
        Index("ix_runs_ws_faults_created", "workspace_id", "created_at", postgresql_where=text("has_faults")),
        Index(
            "ix_runs_ws_security_created", "workspace_id", "created_at", postgresql_where=text("has_security")
        ),
    )
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    agent_version_id: Mapped[UUID] = mapped_column(ForeignKey("agent_versions.id"), index=True)
    suite_id: Mapped[UUID | None] = mapped_column(ForeignKey("test_suites.id"))
    dataset_version_id: Mapped[UUID | None] = mapped_column(ForeignKey("dataset_versions.id"))
    name: Mapped[str] = mapped_column(String(200), default="")
    mode: Mapped[str] = mapped_column(String(32), default="regression")
    # Set when the run starts, from its cases: lets lists filter by kind in SQL.
    has_faults: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    has_security: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    status: Mapped[str] = mapped_column(String(16), default="queued")
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    summary: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    total_executions: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[str] = mapped_column(String(320))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)


class ScenarioExecution(IdMixin, CreatedMixin, Base):
    __tablename__ = "scenario_executions"
    __table_args__ = (
        UniqueConstraint("run_id", "case_key", "repeat_index"),
        CheckConstraint(f"status IN {EXEC_STATUSES}", name="status_valid"),
        Index("ix_exec_run_status", "run_id", "status"),
    )
    run_id: Mapped[UUID] = mapped_column(ForeignKey("evaluation_runs.id", ondelete="CASCADE"))
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    scenario_version_id: Mapped[UUID | None] = mapped_column(ForeignKey("scenario_versions.id"))
    dataset_item_id: Mapped[UUID | None] = mapped_column(ForeignKey("dataset_items.id"))
    case_key: Mapped[str] = mapped_column(String(200))
    case_name: Mapped[str] = mapped_column(String(300), default="")
    category: Mapped[str] = mapped_column(String(64), default="general")
    severity: Mapped[str] = mapped_column(String(16), default="medium")
    tags: Mapped[list[str]] = mapped_column(JSONB, default=list)
    case_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    repeat_index: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="queued")
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    trace_id: Mapped[str | None] = mapped_column(String(32), index=True)
    output: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    state_before: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    state_after: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    capabilities: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    latency_ms: Mapped[float | None] = mapped_column(Float)
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EvaluationResult(IdMixin, CreatedMixin, Base):
    __tablename__ = "evaluation_results"
    __table_args__ = (
        UniqueConstraint("execution_id", "assertion_index"),
        CheckConstraint(f"status IN {RESULT_STATUSES}", name="status_valid"),
        CheckConstraint(
            "trust IS NULL OR trust IN ('judged', 'self_reported', 'observed', 'authenticated', 'verified')",
            name="trust_valid",
        ),
        Index("ix_results_run_status", "run_id", "status"),
        Index("ix_results_ws_status_severity_created", "workspace_id", "status", "severity", "created_at"),
    )
    execution_id: Mapped[UUID] = mapped_column(ForeignKey("scenario_executions.id", ondelete="CASCADE"))
    run_id: Mapped[UUID] = mapped_column(ForeignKey("evaluation_runs.id", ondelete="CASCADE"))
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    assertion_index: Mapped[int] = mapped_column(Integer)
    evaluator: Mapped[str] = mapped_column(String(64))
    evaluator_version: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    required: Mapped[bool] = mapped_column(default=True)
    score: Mapped[float | None] = mapped_column(Float)
    severity: Mapped[str] = mapped_column(String(16))
    control: Mapped[str | None] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(Text)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    # judged | self_reported | observed | authenticated | verified; None for undecided results (ADR-0018)
    trust: Mapped[str | None] = mapped_column(String(16))
    duration_ms: Mapped[float] = mapped_column(Float, default=0)
