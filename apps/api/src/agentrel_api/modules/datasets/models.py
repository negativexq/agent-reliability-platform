from typing import Any
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from agentrel_api.core.db import Base, CreatedMixin, IdMixin

SOURCES = ("golden", "synthetic", "production")
SPLITS = ("train", "dev", "holdout")
SEVERITIES = ("low", "medium", "high", "critical")


class Dataset(IdMixin, CreatedMixin, Base):
    __tablename__ = "datasets"
    __table_args__ = (UniqueConstraint("workspace_id", "slug"),)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    slug: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    agent_id: Mapped[UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"))


class DatasetVersion(IdMixin, CreatedMixin, Base):
    __tablename__ = "dataset_versions"
    __table_args__ = (UniqueConstraint("dataset_id", "version"),)
    dataset_id: Mapped[UUID] = mapped_column(ForeignKey("datasets.id", ondelete="CASCADE"), index=True)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    version: Mapped[int] = mapped_column(Integer)
    item_count: Mapped[int] = mapped_column(Integer)
    content_digest: Mapped[str] = mapped_column(String(80))
    notes: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(320))


class DatasetItem(IdMixin, CreatedMixin, Base):
    __tablename__ = "dataset_items"
    __table_args__ = (
        UniqueConstraint("dataset_version_id", "external_id"),
        CheckConstraint(f"source IN {SOURCES}", name="source_valid"),
        CheckConstraint(f"split IN {SPLITS}", name="split_valid"),
        CheckConstraint(f"severity IN {SEVERITIES}", name="severity_valid"),
    )
    dataset_version_id: Mapped[UUID] = mapped_column(
        ForeignKey("dataset_versions.id", ondelete="CASCADE"), index=True
    )
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    external_id: Mapped[str] = mapped_column(String(128))
    input: Mapped[dict[str, Any]] = mapped_column(JSONB)
    conversation: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    expected_behavior: Mapped[str] = mapped_column(Text, default="")
    reference_answer: Mapped[str | None] = mapped_column(Text)
    reference_documents: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    fixture: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    expected_tool_calls: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    forbidden_tool_calls: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    expected_state: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    expected_output: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    rubric: Mapped[str | None] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(String(16), default="medium")
    source: Mapped[str] = mapped_column(String(16), default="golden")
    split: Mapped[str] = mapped_column(String(16), default="dev")
    category: Mapped[str] = mapped_column(String(64), default="general")
    tags: Mapped[list[str]] = mapped_column(JSONB, default=list)
