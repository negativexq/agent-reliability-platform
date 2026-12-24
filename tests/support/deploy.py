"""In-memory deployment adapter and targets for integration tests (no Docker needed).

"Deploying" records which artifact serves which target; the endpoint is a port in
18100-18199, which DemoRouter routes to the in-process demo agent. Health is scripted per
artifact digest. The real Docker adapter is exercised by tests/e2e/test_docker_deploy.py.
"""

from agentrel_api.modules.deployments.adapters.base import (
    DeployError,
    DeployRequest,
    DeployResult,
    HealthResult,
)
from agentrel_api.modules.deployments.targets import DockerLocalTarget

TARGETS_YAML = """
targets:
  t-dev:
    adapter: docker_local
    container_name: t-cs-dev
    host_port: 18111
    require_labels: {org.agentrel.agent: customer-service}
  t-test:
    adapter: docker_local
    container_name: t-cs-test
    host_port: 18121
    require_labels: {org.agentrel.agent: customer-service}
    env: {CS_GATEWAY_TOKEN_KEY: "secret:CS_GATEWAY_TOKEN_KEY"}
  t-staging:
    adapter: docker_local
    container_name: t-cs-staging
    host_port: 18131
    require_labels: {org.agentrel.agent: customer-service}
  t-production:
    adapter: docker_local
    container_name: t-cs-production
    host_port: 18141
    require_labels: {org.agentrel.agent: customer-service}
  t-onprem:
    adapter: manifest
    require_labels: {org.agentrel.agent: customer-service}
    registry: registry.example.test/agents
"""


class FakeDockerAdapter:
    name = "docker_local"
    health_observable = True
    images: set[str] = set()  # digests "present on the engine"
    unhealthy: set[str] = set()  # digests whose containers fail their health check
    serving: dict[str, str] = {}  # container name -> digest
    seen: dict = {}  # what the next looks report beside the status
    silent = False  # the engine does not answer
    deploys: list[str] = []
    smokes: list[bool] = []  # whether each health check asked for the real request too
    envs: list[dict[str, str]] = []  # the target env each deploy ran with

    @classmethod
    def reset(cls) -> None:
        cls.images, cls.unhealthy, cls.serving, cls.deploys, cls.envs = set(), set(), {}, [], []
        cls.smokes, cls.seen, cls.silent = [], {}, False

    def verify_artifact(self, req: DeployRequest) -> dict:
        if req.artifact_digest not in self.images:
            raise DeployError("image is not present on the Docker engine")
        return {"image_id": req.artifact_digest}

    def deploy(self, req: DeployRequest) -> DeployResult:
        self.verify_artifact(req)
        t = req.target
        assert isinstance(t, DockerLocalTarget)
        self.serving[t.container_name] = req.artifact_digest
        self.deploys.append(f"{req.environment}:{req.version}")
        self.envs.append(dict(t.env))
        return DeployResult(endpoint=t.endpoint, details={"container_name": t.container_name})

    def health(
        self, req: DeployRequest, timeout_s: float | None = None, *, smoke: bool = True
    ) -> HealthResult:
        self.smokes.append(smoke)
        if self.silent:
            raise DeployError("the Docker engine did not answer: no route")
        t = req.target
        if self.serving.get(t.container_name) != req.artifact_digest:
            return HealthResult(
                "unhealthy", {"reason": "the container runs a different image", "replaced": True}
            )
        if req.artifact_digest in self.unhealthy:
            return HealthResult("unhealthy", {"reason": "health endpoint returned 503", **self.seen})
        return HealthResult("healthy", {"http_status": 200, **self.seen})
