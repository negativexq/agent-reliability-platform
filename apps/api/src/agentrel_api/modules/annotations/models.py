"""Evaluation human review (§22): domain experts label evaluation cases.

Deliberately separate from release reviews (business/release approvals live in `releases`):
annotations never approve a release; they produce human labels for judge calibration and
judge-vs-human analysis.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from agentrel_api.core.db import Base, CreatedMixin, IdMixin

TASK_STATUSES = ("open", "disagreement", "resolved")


class AnnotationTask(IdMixin, CreatedMixin, Base):
    __tablename__ = "annotation_tasks"
    __table_args__ = (
        UniqueConstraint("workspace_id", "dedupe_key"),
        CheckConstraint(f"status IN {TASK_STATUSES}", name="status_valid"),
        CheckConstraint("required_annotations BETWEEN 1 AND 5", name="required_range"),
    )
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    run_id: Mapped[UUID] = mapped_column(ForeignKey("evaluation_runs.id", ondelete="CASCADE"), index=True)
    execution_id: Mapped[UUID] = mapped_column(ForeignKey("scenario_executions.id", ondelete="CASCADE"))
    evaluation_result_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("evaluation_results.id", ondelete="CASCADE")
    )
    dedupe_key: Mapped[str] = mapped_column(String(200))
    criterion: Mapped[str] = mapped_column(String(64))
    question: Mapped[str] = mapped_column(Text, default="")
    required_annotations: Mapped[int] = mapped_column(Integer, default=1)
    assignees: Mapped[list[str]] = mapped_column(JSONB, default=list)
    status: Mapped[str] = mapped_column(String(16), default="open", index=True)
    final_verdict: Mapped[str | None] = mapped_column(String(8))
    final_score: Mapped[float | None] = mapped_column(Float)
    resolution: Mapped[str | None] = mapped_column(String(16))  # consensus | adjudication
    resolved_by: Mapped[str | None] = mapped_column(String(320))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    adjudication_comment: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(320))


class Annotation(IdMixin, CreatedMixin, Base):
    """Immutable human label (DB trigger)."""

    __tablename__ = "annotations"
    __table_args__ = (
        UniqueConstraint("task_id", "reviewer"),
        CheckConstraint("verdict IN ('pass', 'fail')", name="verdict_valid"),
    )
    task_id: Mapped[UUID] = mapped_column(ForeignKey("annotation_tasks.id", ondelete="CASCADE"), index=True)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    reviewer: Mapped[str] = mapped_column(String(320))
    verdict: Mapped[str] = mapped_column(String(8))
    score: Mapped[float | None] = mapped_column(Float)
    comment: Mapped[str] = mapped_column(Text, default="")
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
