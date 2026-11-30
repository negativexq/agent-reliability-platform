from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from agentrel_api.core.db import Base, CreatedMixin, IdMixin, utcnow

RISK_LEVELS = ("low", "medium", "high", "critical")
AGENT_TYPES = (
    "conversational",
    "rag",
    "tool_calling",
    "workflow",
    "autonomous",
    "multi_agent",
    "classification",
    "decision_support",
)
INTEGRATIONS = ("http", "sdk")


class Agent(IdMixin, CreatedMixin, Base):
    __tablename__ = "agents"
    __table_args__ = (
        UniqueConstraint("workspace_id", "slug"),
        CheckConstraint(f"risk_level IN {RISK_LEVELS}", name="risk_valid"),
        CheckConstraint(f"agent_type IN {AGENT_TYPES}", name="type_valid"),
    )
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    slug: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    owner: Mapped[str] = mapped_column(String(200), default="")
    team: Mapped[str] = mapped_column(String(200), default="")
    domain: Mapped[str] = mapped_column(String(200), default="")
    risk_level: Mapped[str] = mapped_column(String(16))
    agent_type: Mapped[str] = mapped_column(String(32))
    framework: Mapped[str] = mapped_column(String(64), default="custom")
    integration_method: Mapped[str] = mapped_column(String(32), default="http")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Set when archived: hidden from lists and pickers, history kept (versions are insert-only).
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AgentVersion(IdMixin, CreatedMixin, Base):
    """Immutable snapshot. Never updated (DB trigger)."""

    __tablename__ = "agent_versions"
    __table_args__ = (UniqueConstraint("agent_id", "version"),)
    agent_id: Mapped[UUID] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"), index=True)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    version: Mapped[str] = mapped_column(String(64))
    adapter_config: Mapped[dict[str, Any]] = mapped_column(JSONB)
    agent_config: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    model_identifier: Mapped[str | None] = mapped_column(String(200))
    model_parameters: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    prompt_version: Mapped[str | None] = mapped_column(String(100))
    tool_schemas: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    contract: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    guardrail_config: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    capabilities: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    source_commit: Mapped[str | None] = mapped_column(String(64))
    artifact_digest: Mapped[str] = mapped_column(String(80), index=True)
    # Deployable artifact bound to this version, e.g. {"type": "oci_image", "image_id":
    # "sha256:…", "reference": "agentrel/cs-demo-agent:5.0.0"}. Empty: not deployable.
    artifact: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    notes: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(320))
