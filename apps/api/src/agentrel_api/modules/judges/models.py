from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from agentrel_api.core.db import Base, CreatedMixin, IdMixin

VERDICTS = ("pass", "fail")
CAL_RUN_STATUSES = ("queued", "running", "completed", "failed")


class Judge(IdMixin, CreatedMixin, Base):
    __tablename__ = "judges"
    __table_args__ = (UniqueConstraint("workspace_id", "slug"),)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    slug: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(200))
    latest_version: Mapped[int] = mapped_column(Integer, default=0)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)


class JudgeVersion(IdMixin, CreatedMixin, Base):
    """Immutable judge configuration: provider, model, prompt + rubric versions, scale, threshold,
    temperature, examples. Results reference the exact version and its digest."""

    __tablename__ = "judge_versions"
    __table_args__ = (UniqueConstraint("judge_id", "version"),)
    judge_id: Mapped[UUID] = mapped_column(ForeignKey("judges.id", ondelete="CASCADE"), index=True)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    version: Mapped[int] = mapped_column(Integer)
    definition: Mapped[dict[str, Any]] = mapped_column(JSONB)
    digest: Mapped[str] = mapped_column(String(80))
    created_by: Mapped[str] = mapped_column(String(320))


class CalibrationSet(IdMixin, CreatedMixin, Base):
    """Human-labelled cases used to measure a judge — not the agent."""

    __tablename__ = "calibration_sets"
    __table_args__ = (UniqueConstraint("workspace_id", "slug"),)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    slug: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    criterion: Mapped[str] = mapped_column(String(64))
    rubric: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(320))


class CalibrationItem(IdMixin, CreatedMixin, Base):
    """Immutable labelled case. `human_verdict` is the reference label."""

    __tablename__ = "calibration_items"
    __table_args__ = (
        UniqueConstraint("set_id", "external_id"),
        CheckConstraint(f"human_verdict IN {VERDICTS}", name="verdict_valid"),
    )
    set_id: Mapped[UUID] = mapped_column(ForeignKey("calibration_sets.id", ondelete="CASCADE"), index=True)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    external_id: Mapped[str] = mapped_column(String(128))
    turns: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)  # [{role, content}]
    tool_calls: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    looked_up: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)  # judge-v4 evidence
    state_changes: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    observed_state: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # judge-v2 evidence
    request_context: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # judge-v2 evidence
    reference: Mapped[str | None] = mapped_column(Text)
    human_verdict: Mapped[str] = mapped_column(String(8))
    human_score: Mapped[float | None] = mapped_column(Float)
    labeled_by: Mapped[str] = mapped_column(String(320))
    source: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class CalibrationRun(IdMixin, CreatedMixin, Base):
    __tablename__ = "calibration_runs"
    __table_args__ = (CheckConstraint(f"status IN {CAL_RUN_STATUSES}", name="status_valid"),)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    set_id: Mapped[UUID] = mapped_column(ForeignKey("calibration_sets.id", ondelete="CASCADE"), index=True)
    judge_version_id: Mapped[UUID] = mapped_column(ForeignKey("judge_versions.id"), index=True)
    status: Mapped[str] = mapped_column(String(16), default="queued")
    item_ids: Mapped[list[str]] = mapped_column(JSONB, default=list)  # pinned at creation
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    error: Mapped[str | None] = mapped_column(Text)
    # judge version + provider settings the run measured (None: unknown or changed mid-run)
    runtime_digest: Mapped[str | None] = mapped_column(String(80))
    runtime: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_by: Mapped[str] = mapped_column(String(320))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CalibrationResult(IdMixin, CreatedMixin, Base):
    __tablename__ = "calibration_results"
    __table_args__ = (UniqueConstraint("run_id", "item_id"),)
    run_id: Mapped[UUID] = mapped_column(ForeignKey("calibration_runs.id", ondelete="CASCADE"), index=True)
    item_id: Mapped[UUID] = mapped_column(ForeignKey("calibration_items.id", ondelete="CASCADE"))
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(16))  # PASS | FAIL | INCONCLUSIVE | ERROR
    score: Mapped[float | None] = mapped_column(Float)
    human_verdict: Mapped[str] = mapped_column(String(8))
    rationale: Mapped[str] = mapped_column(Text, default="")
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
