from typing import Any
from uuid import UUID

from sqlalchemy import ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from agentrel_api.core.db import Base, CreatedMixin, IdMixin


class Experiment(IdMixin, CreatedMixin, Base):
    """Baseline vs candidate on the same pinned cases (§18). Status is derived from its runs."""

    __tablename__ = "experiments"
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    hypothesis: Mapped[str] = mapped_column(Text, default="")
    description: Mapped[str] = mapped_column(Text, default="")
    agent_id: Mapped[UUID] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"), index=True)
    baseline_version_id: Mapped[UUID] = mapped_column(ForeignKey("agent_versions.id"))
    candidate_version_id: Mapped[UUID] = mapped_column(ForeignKey("agent_versions.id"))
    suite_id: Mapped[UUID | None] = mapped_column(ForeignKey("test_suites.id"))
    dataset_version_id: Mapped[UUID | None] = mapped_column(ForeignKey("dataset_versions.id"))
    environment: Mapped[str] = mapped_column(String(32), default="sandbox")
    repeat: Mapped[int | None] = mapped_column(Integer)
    baseline_run_id: Mapped[UUID] = mapped_column(ForeignKey("evaluation_runs.id"))
    candidate_run_id: Mapped[UUID] = mapped_column(ForeignKey("evaluation_runs.id"))
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_by: Mapped[str] = mapped_column(String(320))
