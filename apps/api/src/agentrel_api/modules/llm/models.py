from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, Float, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from agentrel_api.core.db import Base, CreatedMixin, IdMixin, utcnow

PROVIDER_KINDS = ("openai_compatible",)
STRUCTURED_MODES = ("json_schema", "json_object", "prompt")
REASONING_EFFORTS = ("none", "low", "medium", "high")
REQUEST_STYLES = ("chat", "reasoning")


class ModelProvider(IdMixin, CreatedMixin, Base):
    """Connection settings for an LLM endpoint (Ollama, LiteLLM, vLLM, OpenAI-compatible).

    Mutable configuration, audit-logged. Evidence never depends on this row: every judge or
    simulator result records the provider slug, base URL host and model it actually used.
    """

    __tablename__ = "model_providers"
    __table_args__ = (
        UniqueConstraint("workspace_id", "slug"),
        CheckConstraint("kind IN (" + ", ".join(f"'{k}'" for k in PROVIDER_KINDS) + ")", name="kind_valid"),
        CheckConstraint(f"structured_output IN {STRUCTURED_MODES}", name="structured_valid"),
        CheckConstraint(f"request_style IN {REQUEST_STYLES}", name="request_style_valid"),
    )
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    slug: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(32), default="openai_compatible")
    base_url: Mapped[str] = mapped_column(String(500))
    api_key_ref: Mapped[str | None] = mapped_column(String(100))  # "secret:NAME" only
    default_model: Mapped[str] = mapped_column(String(200))
    structured_output: Mapped[str] = mapped_column(String(16), default="json_schema")
    timeout_seconds: Mapped[float] = mapped_column(Float, default=60)
    # Sent as `reasoning_effort` when set (e.g. "none" disables thinking on Ollama / OpenAI reasoning models).
    reasoning_effort: Mapped[str | None] = mapped_column(String(16))
    # `chat`: temperature, max_tokens and seed, as most OpenAI-compatible servers take them.
    # `reasoning`: OpenAI's reasoning models refuse those; they get max_completion_tokens with
    # room for the reasoning tokens, and no temperature or seed.
    request_style: Mapped[str] = mapped_column(String(16), default="chat", server_default="chat")
    # Optional pricing (USD per 1M tokens). Unknown price ⇒ cost stays unknown, never zero.
    input_price_per_mtok: Mapped[float | None] = mapped_column(Float)
    output_price_per_mtok: Mapped[float | None] = mapped_column(Float)
    created_by: Mapped[str] = mapped_column(String(320))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ModelPrice(IdMixin, CreatedMixin, Base):
    """What a model costs, for pricing the token usage agents report. Separate from providers:
    an agent's model is usually not one the platform calls. Mutable and audit-logged; a trace is
    priced when it is recorded, so a new price applies to traces recorded after it."""

    __tablename__ = "model_prices"
    __table_args__ = (UniqueConstraint("workspace_id", "model"),)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    model: Mapped[str] = mapped_column(String(200))
    input_price_per_mtok: Mapped[float] = mapped_column(Float)  # USD per 1M input tokens
    output_price_per_mtok: Mapped[float] = mapped_column(Float)
    updated_by: Mapped[str] = mapped_column(String(320))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
