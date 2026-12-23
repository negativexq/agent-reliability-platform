from typing import Any
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Identity, Index, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from agentrel_api.core.db import Base, CreatedMixin, IdMixin

DECISIONS = ("PASS", "BLOCK", "REVIEW", "INCONCLUSIVE")


class Release(IdMixin, CreatedMixin, Base):
    __tablename__ = "releases"
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    agent_version_id: Mapped[UUID] = mapped_column(ForeignKey("agent_versions.id"), index=True)
    artifact_digest: Mapped[str] = mapped_column(String(80))
    policy_version_id: Mapped[UUID] = mapped_column(ForeignKey("policy_versions.id"))
    evaluation_run_ids: Mapped[list[str]] = mapped_column(JSONB)
    baseline_run_id: Mapped[UUID | None] = mapped_column(ForeignKey("evaluation_runs.id"))
    created_by: Mapped[str] = mapped_column(String(320))


class ReleaseDecision(IdMixin, CreatedMixin, Base):
    """Append-only. The newest row is the current decision for a release."""

    __tablename__ = "release_decisions"
    __table_args__ = (CheckConstraint(f"decision IN {DECISIONS}", name="decision_valid"),)
    release_id: Mapped[UUID] = mapped_column(ForeignKey("releases.id", ondelete="CASCADE"), index=True)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    decision: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(Text)
    rule_results: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB)
    evidence_digest: Mapped[str] = mapped_column(String(80))
    created_by: Mapped[str] = mapped_column(String(320))
    # The decision signed as an in-toto statement in a DSSE envelope (ADR-0025); None when the
    # platform had no signing key when it decided.
    attestation: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class ReleaseReview(IdMixin, CreatedMixin, Base):
    """Human release review. Bound to a decision and the exact artifact digest."""

    __tablename__ = "release_reviews"
    __table_args__ = (CheckConstraint("verdict IN ('approve', 'reject')", name="verdict_valid"),)
    release_id: Mapped[UUID] = mapped_column(ForeignKey("releases.id", ondelete="CASCADE"), index=True)
    decision_id: Mapped[UUID] = mapped_column(ForeignKey("release_decisions.id"))
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    artifact_digest: Mapped[str] = mapped_column(String(80))
    reviewer: Mapped[str] = mapped_column(String(320))
    verdict: Mapped[str] = mapped_column(String(16))
    comment: Mapped[str] = mapped_column(Text, default="")


class ArtifactWithdrawal(IdMixin, CreatedMixin, Base):
    """Somebody took back what was decided about an artifact. Append-only: the last row of an artifact
    counts, and a later PASS has to name it (ADR-0037)."""

    __tablename__ = "artifact_withdrawals"
    __table_args__ = (Index("ix_artifact_withdrawals_artifact", "workspace_id", "artifact_digest", "seq"),)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True))
    artifact_digest: Mapped[str] = mapped_column(String(80))
    actor: Mapped[str] = mapped_column(String(320))
    reason: Mapped[str] = mapped_column(Text)
