"""DeploymentAdapter interface (§28). Adapters run in the worker only."""

from dataclasses import dataclass, field
from typing import Any, Protocol


class DeployError(RuntimeError):
    """The adapter could not deploy. The environment keeps its previous deployment."""


@dataclass(frozen=True)
class DeployRequest:
    deployment_id: str
    environment: str
    agent: str
    version: str
    artifact_digest: str  # content-addressed image id; the only image reference ever used
    artifact: dict[str, Any]
    target_name: str
    target: Any  # DockerLocalTarget | ManifestTarget
    config_ref: str
    release: dict[str, Any] | None = None  # {id, decision_id, decision, evidence_digest}
    behavior: dict[str, Any] | None = None  # {keys, digest} when the target declares behavior (ADR-0024)
    attestation: dict[str, Any] | None = None  # the signed release decision (ADR-0025)


@dataclass
class DeployResult:
    endpoint: str | None
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class HealthResult:
    status: str  # healthy | unhealthy | not_observable
    details: dict[str, Any] = field(default_factory=dict)


class DeploymentAdapter(Protocol):
    name: str
    health_observable: bool

    def verify_artifact(self, req: DeployRequest) -> dict[str, Any]:
        """Raise DeployError unless the artifact exists and carries the required labels."""
        ...

    def deploy(self, req: DeployRequest) -> DeployResult: ...

    def health(
        self, req: DeployRequest, timeout_s: float | None = None, *, smoke: bool = True
    ) -> HealthResult: ...
