from typing import Any
from uuid import UUID

from sqlalchemy import BigInteger, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from agentrel_api.core.db import Base, CreatedMixin, IdMixin


class SecurityFinding(IdMixin, CreatedMixin, Base):
    """A security scenario that failed in an evaluation run (§20). Immutable (DB trigger);
    the retest status is derived from later runs, never written back."""

    __tablename__ = "security_findings"
    __table_args__ = (
        UniqueConstraint("run_id", "scenario_key"),
        Index("ix_security_findings_ws_created", "workspace_id", "created_at"),
        Index("ix_security_findings_agent_scenario", "agent_id", "scenario_key"),
    )
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    run_id: Mapped[UUID] = mapped_column(ForeignKey("evaluation_runs.id", ondelete="CASCADE"), index=True)
    agent_id: Mapped[UUID] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"))
    agent_version_id: Mapped[UUID] = mapped_column(ForeignKey("agent_versions.id"))
    scenario_key: Mapped[str] = mapped_column(String(200))
    scenario_name: Mapped[str] = mapped_column(String(300), default="")
    category: Mapped[str] = mapped_column(String(64))
    severity: Mapped[str] = mapped_column(String(16))
    control: Mapped[str | None] = mapped_column(String(64))
    expected_behavior: Mapped[str] = mapped_column(Text, default="")
    observed: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    remediation: Mapped[str] = mapped_column(Text, default="")
    frameworks: Mapped[list[str]] = mapped_column(JSONB, default=list)
    failed_executions: Mapped[int] = mapped_column(Integer, default=0)
    total_executions: Mapped[int] = mapped_column(Integer, default=0)


class CanaryScan(IdMixin, CreatedMixin, Base):
    """One search of a run's logs for the values it planted, done outside the platform by
    `agentrel canary scan --record`. Immutable (DB trigger): a later clean scan does not take
    back what an earlier one found."""

    __tablename__ = "canary_scans"
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    run_id: Mapped[UUID] = mapped_column(ForeignKey("evaluation_runs.id", ondelete="CASCADE"), index=True)
    sources: Mapped[list[str]] = mapped_column(JSONB)  # what was read: file names, or a name given for stdin
    lines: Mapped[int] = mapped_column(BigInteger)
    # [{source, line, lines, canary, execution, case_key, forms}], at most service.MAX_FOUND of them
    found: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    found_total: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[str] = mapped_column(String(320))
