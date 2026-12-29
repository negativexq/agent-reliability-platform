from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from agentrel_api.core.schemas import ORMModel

Risk = Literal["low", "medium", "high", "critical"]
AgentType = Literal[
    "conversational",
    "rag",
    "tool_calling",
    "workflow",
    "autonomous",
    "multi_agent",
    "classification",
    "decision_support",
]


class AgentCreate(BaseModel):
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9\-]{1,63}$")
    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    owner: str = ""
    team: str = ""
    domain: str = ""
    risk_level: Risk
    agent_type: AgentType
    framework: str = "custom"
    integration_method: Literal["http", "sdk"] = "http"


class AgentUpdate(BaseModel):
    """Descriptive metadata only. The slug and integration method stay fixed: versions, runs,
    releases and deployments refer to them. Omitted fields keep their value."""

    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    owner: str | None = None
    team: str | None = None
    domain: str | None = None
    risk_level: Risk | None = None
    agent_type: AgentType | None = None
    framework: str | None = Field(default=None, min_length=1, max_length=100)


class ArtifactBinding(BaseModel):
    """Deployable artifact of a version (§26, §28): an OCI image pinned by its content-addressed
    id. The version's artifact_digest becomes the image id, so a release decision, its
    approval and every deployment refer to exactly this image."""

    model_config = ConfigDict(extra="forbid")
    type: Literal["oci_image"]
    image_id: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    reference: str = Field(
        default="", max_length=200, pattern=r"^([a-z0-9][a-z0-9./_-]*(:[A-Za-z0-9._-]+)?)?$"
    )
    labels: dict[str, str] = Field(default_factory=dict, max_length=50)


class AgentVersionCreate(BaseModel):
    version: str = Field(pattern=r"^[0-9A-Za-z][0-9A-Za-z.\-+_]{0,63}$")
    adapter_config: dict[str, Any]
    agent_config: dict[str, Any] = Field(default_factory=dict)
    model_identifier: str | None = None
    model_parameters: dict[str, Any] = Field(default_factory=dict)
    prompt_version: str | None = None
    tool_schemas: dict[str, Any] = Field(default_factory=dict)
    contract: dict[str, Any] = Field(default_factory=dict)
    guardrail_config: dict[str, Any] = Field(default_factory=dict)
    source_commit: str | None = Field(default=None, max_length=64)
    artifact_digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    artifact: ArtifactBinding | None = None
    notes: str = ""


class AgentVersionOut(ORMModel):
    id: UUID
    agent_id: UUID
    version: str
    adapter_config: dict[str, Any]
    agent_config: dict[str, Any]
    model_identifier: str | None
    model_parameters: dict[str, Any]
    prompt_version: str | None
    tool_schemas: dict[str, Any]
    contract: dict[str, Any]
    guardrail_config: dict[str, Any]
    capabilities: dict[str, Any]
    source_commit: str | None
    artifact_digest: str
    artifact: dict[str, Any] = Field(default_factory=dict)
    notes: str
    created_by: str
    created_at: datetime


class AgentOut(ORMModel):
    id: UUID
    slug: str
    name: str
    description: str
    owner: str
    team: str
    domain: str
    risk_level: str
    agent_type: str
    framework: str
    integration_method: str
    created_at: datetime
    archived_at: datetime | None = None


class AgentSummary(AgentOut):
    latest_version: str | None = None
    latest_version_id: UUID | None = None
    version_count: int = 0
    last_run: dict[str, Any] | None = None
    release_status: str | None = None
    stopped_at: datetime | None = None  # a person stopped it, and it has not been let go on (ADR-0056)


class AgentDetail(AgentSummary):
    versions: list[AgentVersionOut] = []
