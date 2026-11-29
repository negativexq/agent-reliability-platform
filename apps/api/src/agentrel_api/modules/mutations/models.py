from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from agentrel_api.core.db import Base, CreatedMixin, IdMixin

MUTATION_KINDS = ("trace", "behavioral")
MUTATION_RUN_STATUSES = ("queued", "running", "completed", "failed")
MUTANT_STATUSES = ("KILLED", "SURVIVED", "INVALID", "EQUIVALENT", "ERROR")


class MutationRun(IdMixin, CreatedMixin, Base):
    """Measures how well a suite's assertions detect deliberately injected defects (§24).

    - trace: mutate the recorded evidence of a completed run and re-run the deterministic
      assertions (no agent calls)
    - behavioral: re-run the suite against an isolated, config-patched agent per mutant
    """

    __tablename__ = "mutation_runs"
    __table_args__ = (
        CheckConstraint(f"kind IN {MUTATION_KINDS}", name="kind_valid"),
        CheckConstraint(f"status IN {MUTATION_RUN_STATUSES}", name="status_valid"),
        Index("ix_mutation_runs_ws_created", "workspace_id", "created_at"),
    )
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(200), default="")
    source_run_id: Mapped[UUID] = mapped_column(ForeignKey("evaluation_runs.id"), index=True)
    agent_version_id: Mapped[UUID] = mapped_column(ForeignKey("agent_versions.id"))
    status: Mapped[str] = mapped_column(String(16), default="queued")
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    summary: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    error: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(320))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MutationResult(IdMixin, CreatedMixin, Base):
    """One mutant's outcome. Immutable once written (database trigger)."""

    __tablename__ = "mutation_results"
    __table_args__ = (
        UniqueConstraint("mutation_run_id", "mutant_key"),
        CheckConstraint(f"status IN {MUTANT_STATUSES}", name="status_valid"),
    )
    mutation_run_id: Mapped[UUID] = mapped_column(
        ForeignKey("mutation_runs.id", ondelete="CASCADE"), index=True
    )
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    mutant_key: Mapped[str] = mapped_column(String(300))
    operator: Mapped[str] = mapped_column(String(64))
    target: Mapped[str] = mapped_column(String(200), default="")
    case_key: Mapped[str | None] = mapped_column(String(200))
    execution_id: Mapped[UUID | None] = mapped_column(ForeignKey("scenario_executions.id"))
    evaluation_run_id: Mapped[UUID | None] = mapped_column(ForeignKey("evaluation_runs.id"))
    status: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(Text, default="")
    killed_by: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    hint: Mapped[str | None] = mapped_column(Text)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
