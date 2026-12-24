from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from agentrel_api.core.db import Base, CreatedMixin, IdMixin


class Scenario(IdMixin, CreatedMixin, Base):
    __tablename__ = "scenarios"
    __table_args__ = (UniqueConstraint("workspace_id", "slug"),)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    slug: Mapped[str] = mapped_column(String(128))
    name: Mapped[str] = mapped_column(String(300))
    agent_id: Mapped[UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"))
    category: Mapped[str] = mapped_column(String(64))
    severity: Mapped[str] = mapped_column(String(16))
    latest_version: Mapped[int] = mapped_column(Integer, default=0)


class ScenarioVersion(IdMixin, CreatedMixin, Base):
    __tablename__ = "scenario_versions"
    __table_args__ = (UniqueConstraint("scenario_id", "version"),)
    scenario_id: Mapped[UUID] = mapped_column(ForeignKey("scenarios.id", ondelete="CASCADE"), index=True)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    version: Mapped[int] = mapped_column(Integer)
    definition: Mapped[dict[str, Any]] = mapped_column(JSONB)
    source_yaml: Mapped[str] = mapped_column(Text)
    digest: Mapped[str] = mapped_column(String(80))
    created_by: Mapped[str] = mapped_column(String(320))


class TestSuite(IdMixin, CreatedMixin, Base):
    __tablename__ = "test_suites"
    __table_args__ = (UniqueConstraint("workspace_id", "slug"),)
    __test__ = False  # not a pytest class
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    slug: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    agent_id: Mapped[UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"))


class SuiteScenario(Base):
    __tablename__ = "suite_scenarios"
    suite_id: Mapped[UUID] = mapped_column(ForeignKey("test_suites.id", ondelete="CASCADE"), primary_key=True)
    scenario_id: Mapped[UUID] = mapped_column(
        ForeignKey("scenarios.id", ondelete="CASCADE"), primary_key=True
    )


class TestApproval(IdMixin, CreatedMixin, Base):
    """What happened to a suite's content, a dataset version or a version of an LLM judge: someone chose
    other scenarios (`change`), a reviewer read it (`approve`) or took that back (`withdraw`). Append-only,
    one order for all three: the last verdict on a digest counts (ADR-0036)."""

    __tablename__ = "test_approvals"
    __test__ = False  # not a pytest class
    __table_args__ = (
        CheckConstraint("verdict IN ('change', 'approve', 'withdraw')", name="verdict_valid"),
        CheckConstraint(
            "num_nonnulls(suite_id, dataset_version_id, judge_version_id) = 1", name="one_subject"
        ),
        Index("ix_test_approvals_suite", "suite_id", "digest", "seq"),
        Index("ix_test_approvals_dataset", "dataset_version_id", "seq"),
        Index("ix_test_approvals_judge", "judge_version_id", "seq"),
    )
    suite_id: Mapped[UUID | None] = mapped_column(ForeignKey("test_suites.id", ondelete="CASCADE"))
    dataset_version_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("dataset_versions.id", ondelete="CASCADE")
    )
    judge_version_id: Mapped[UUID | None] = mapped_column(ForeignKey("judge_versions.id", ondelete="CASCADE"))
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True))
    verdict: Mapped[str] = mapped_column(String(16))
    digest: Mapped[str] = mapped_column(String(80))  # of the suite's content; "" for a change
    content: Mapped[list[Any]] = mapped_column(JSONB, default=list)  # approve: [{key, version, digest}]
    actor: Mapped[str] = mapped_column(String(320))
    comment: Mapped[str] = mapped_column(Text, default="")
