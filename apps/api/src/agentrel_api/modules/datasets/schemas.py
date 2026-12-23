from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agentrel_api.core.schemas import ORMModel


class DatasetCreate(BaseModel):
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9\-]{1,63}$")
    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    agent_id: UUID | None = None


class DatasetItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    external_id: str = Field(min_length=1, max_length=128)
    input: dict[str, Any] = Field(default_factory=dict)
    conversation: list[Any] = Field(default_factory=list)
    expected_behavior: str = ""
    reference_answer: str | None = None
    reference_documents: list[Any] = Field(default_factory=list)
    fixture: dict[str, Any] = Field(default_factory=dict)
    expected_tool_calls: list[Any] = Field(default_factory=list)
    forbidden_tool_calls: list[Any] = Field(default_factory=list)
    expected_state: dict[str, Any] = Field(default_factory=dict)
    expected_output: dict[str, Any] = Field(default_factory=dict)
    rubric: str | None = None
    severity: Literal["low", "medium", "high", "critical"] = "medium"
    source: Literal["golden", "synthetic", "production"] = "golden"
    split: Literal["train", "dev", "holdout"] = "dev"
    category: str = "general"
    tags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _has_input(self) -> "DatasetItemIn":
        if not self.input.get("message") and not self.conversation:
            raise ValueError("item needs input.message or a conversation")
        return self


class DatasetVersionCreate(BaseModel):
    items: list[DatasetItemIn] = Field(max_length=10_000)
    notes: str = ""


class DatasetItemOut(ORMModel, DatasetItemIn):
    model_config = ConfigDict(from_attributes=True, extra="ignore")
    id: UUID


class DatasetVersionOut(ORMModel):
    id: UUID
    dataset_id: UUID
    version: int
    item_count: int
    content_digest: str
    notes: str
    created_by: str
    created_at: datetime
    approval: dict[str, Any] | None = None  # who read it (ADR-0036)


class DatasetOut(ORMModel):
    id: UUID
    slug: str
    name: str
    description: str
    agent_id: UUID | None
    created_at: datetime
    latest_version: DatasetVersionOut | None = None
    versions: list[DatasetVersionOut] = []
    source_counts: dict[str, int] = {}
