from datetime import datetime
from typing import Any
from uuid import UUID

from agentrel_guardrails.approvals import APPROVAL_STATES
from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from agentrel_api.core.db import Base, CreatedMixin, IdMixin


class ApprovalRequest(IdMixin, CreatedMixin, Base):
    """Agent business approval (§22): a human authorizes one specific action of an agent.

    Bound to actor, tenant, execution, action and parameters (`binding_digest`) and to an
    expiry. Not to be confused with evaluation review (annotations) or release review."""

    __tablename__ = "approval_requests"
    __table_args__ = (
        CheckConstraint(f"state IN {APPROVAL_STATES}", name="state_valid"),
        Index("ix_approval_requests_ws_state", "workspace_id", "state", "created_at"),
        Index("ix_approval_requests_person", "workspace_id", "decided_by", "decided_at"),
        Index("ix_approval_requests_decided", "workspace_id", "decided_at"),
    )
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    agent_id: Mapped[UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(100))
    actor: Mapped[str] = mapped_column(String(200))
    tenant: Mapped[str] = mapped_column(String(200))
    execution: Mapped[str] = mapped_column(String(200))
    params: Mapped[dict[str, Any]] = mapped_column(JSONB)
    binding_digest: Mapped[str] = mapped_column(String(80))
    reason: Mapped[str] = mapped_column(Text, default="")
    state: Mapped[str] = mapped_column(String(16), default="REQUESTED")
    requested_by: Mapped[str] = mapped_column(String(320))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[str | None] = mapped_column(String(320))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_comment: Mapped[str | None] = mapped_column(Text)
    # how long the person had for it at most, and how many words were new to them (approvals.pace)
    had_ms: Mapped[int | None] = mapped_column(BigInteger)
    new_words: Mapped[int | None] = mapped_column(Integer)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consumed_ref: Mapped[str | None] = mapped_column(String(200))
