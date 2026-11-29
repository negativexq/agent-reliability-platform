from typing import Any
from uuid import UUID

from sqlalchemy import ForeignKey, Integer, String, Text, UniqueConstraint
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
