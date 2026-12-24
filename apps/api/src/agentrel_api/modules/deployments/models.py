from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from agentrel_api.core.db import Base, CreatedMixin, IdMixin, utcnow
from agentrel_api.modules.deployments.lifecycle import DEPLOYMENT_STATES, IN_PROGRESS

ENV_KINDS = ("development", "test", "staging", "production", "onprem")
GATES = ("none", "release")
HEALTH = ("unknown", "healthy", "unhealthy", "not_observable")
DEPLOY_ROLES = ("engineer", "reviewer", "admin")


class Environment(IdMixin, CreatedMixin, Base):
    """A place an agent version runs. The deployment target it points at is server
    configuration (deploy-targets.yaml); the environment only names it."""

    __tablename__ = "environments"
    __table_args__ = (
        UniqueConstraint("workspace_id", "slug"),
        CheckConstraint(f"kind IN {ENV_KINDS}", name="kind_valid"),
        CheckConstraint(f"gate IN {GATES}", name="gate_valid"),
        CheckConstraint(f"required_role IN {DEPLOY_ROLES}", name="role_valid"),
    )
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    slug: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(16))
    description: Mapped[str] = mapped_column(Text, default="")
    target: Mapped[str] = mapped_column(String(64))
    # none: any registered version may run here (development / test environments).
    # release: only an artifact whose release decision is PASS (§28).
    gate: Mapped[str] = mapped_column(String(16), default="release")
    promote_from_id: Mapped[UUID | None] = mapped_column(ForeignKey("environments.id", ondelete="SET NULL"))
    required_role: Mapped[str] = mapped_column(String(16), default="engineer")
    # right after a deploy that does not work, and after this long without working later (0: never)
    auto_rollback: Mapped[bool] = mapped_column(Boolean, default=True)
    rollback_after_minutes: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # only a release decided under a policy version a reviewer approved (ADR-0035)
    require_approved_policy: Mapped[bool] = mapped_column(Boolean, default=False)
    require_approved_tests: Mapped[bool] = mapped_column(Boolean, default=False)
    position: Mapped[int] = mapped_column(default=0)
    created_by: Mapped[str] = mapped_column(String(320))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


_in_progress = ", ".join(f"'{s}'" for s in IN_PROGRESS)


class Deployment(IdMixin, CreatedMixin, Base):
    """One attempt to run one artifact in one environment. Identity columns (environment,
    version, artifact, release decision) are immutable (DB trigger); only lifecycle columns
    change, and every change is recorded in deployment_events."""

    __tablename__ = "deployments"
    __table_args__ = (
        CheckConstraint(f"status IN {DEPLOYMENT_STATES}", name="status_valid"),
        CheckConstraint(f"health_status IN {HEALTH}", name="health_valid"),
        CheckConstraint("kind IN ('deploy', 'rollback')", name="kind_valid"),
        Index("ix_deployments_env_created", "environment_id", "created_at"),
        Index("ix_deployments_ws_created", "workspace_id", "created_at"),
        Index("ux_deployments_env_active", "environment_id", unique=True, postgresql_where=text("active")),
        Index(
            "ux_deployments_env_in_progress",
            "environment_id",
            unique=True,
            postgresql_where=text(f"status IN ({_in_progress})"),
        ),
    )
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    environment_id: Mapped[UUID] = mapped_column(ForeignKey("environments.id", ondelete="CASCADE"))
    agent_id: Mapped[UUID] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"))
    agent_version_id: Mapped[UUID] = mapped_column(ForeignKey("agent_versions.id"))
    release_id: Mapped[UUID | None] = mapped_column(ForeignKey("releases.id"))
    release_decision_id: Mapped[UUID | None] = mapped_column(ForeignKey("release_decisions.id"))
    decision: Mapped[str | None] = mapped_column(String(16))
    evidence_digest: Mapped[str | None] = mapped_column(String(80))
    artifact_digest: Mapped[str] = mapped_column(String(80))
    artifact: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    target: Mapped[str] = mapped_column(String(64))
    adapter: Mapped[str] = mapped_column(String(32))
    config_ref: Mapped[str] = mapped_column(String(160))
    # the target configuration this deployment ran with (secret names, never values); a
    # rollback runs the restored deployment's, so it brings back the config with the image
    target_config: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    # the behavioral fingerprint (ADR-0024): image + declared behavioral settings; None if undeclared
    behavior_digest: Mapped[str | None] = mapped_column(String(71))
    kind: Mapped[str] = mapped_column(String(16), default="deploy")
    previous_deployment_id: Mapped[UUID | None] = mapped_column(ForeignKey("deployments.id"))
    rollback_of_id: Mapped[UUID | None] = mapped_column(ForeignKey("deployments.id"))
    requested_by: Mapped[str] = mapped_column(String(320))
    reason: Mapped[str] = mapped_column(Text, default="")
    # lifecycle (mutable)
    status: Mapped[str] = mapped_column(String(16), default="CREATED")
    health_status: Mapped[str] = mapped_column(String(16), default="unknown")
    active: Mapped[bool] = mapped_column(Boolean, default=False)
    checks: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    endpoint: Mapped[str | None] = mapped_column(String(300))
    error: Mapped[str | None] = mapped_column(Text)
    deployed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    healthy_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    health_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DeploymentEvent(IdMixin, CreatedMixin, Base):
    """Append-only (DB trigger): every state transition of a deployment."""

    __tablename__ = "deployment_events"
    __table_args__ = (Index("ix_deployment_events_dep", "deployment_id", "created_at"),)
    deployment_id: Mapped[UUID] = mapped_column(ForeignKey("deployments.id", ondelete="CASCADE"))
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    from_status: Mapped[str | None] = mapped_column(String(16))
    to_status: Mapped[str] = mapped_column(String(16))
    actor: Mapped[str] = mapped_column(String(320))
    reason: Mapped[str] = mapped_column(Text, default="")
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
