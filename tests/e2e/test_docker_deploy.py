"""The Docker deployment adapter against the real local Docker engine.

Needs Docker and the demo images (scripts/build_demo_images.sh); skipped otherwise. Uses its
own container name and port so it never touches the demo environments.
"""

import shutil
import subprocess
import uuid
from dataclasses import replace

import httpx
import pytest
from agentrel_api.modules.deployments.adapters.base import DeployError, DeployRequest
from agentrel_api.modules.deployments.adapters.docker_local import DockerLocalAdapter
from agentrel_api.modules.deployments.targets import config_ref, parse_targets

pytestmark = pytest.mark.e2e

TARGET = """
targets:
  e2e:
    adapter: docker_local
    container_name: agentrel-e2e-adapter
    host_port: 18190
    require_labels: {org.agentrel.agent: customer-service}
    env: {CS_BACKEND_URL: "http://host.docker.internal:8101"}
    extra_hosts: ["host.docker.internal:host-gateway"]
    health_timeout_seconds: 30
"""


def _image(tag: str) -> str | None:
    if not shutil.which("docker"):
        return None
    res = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", f"agentrel/cs-demo-agent:{tag}"],
        capture_output=True,
        text=True,
        check=False,
    )
    return res.stdout.strip() if res.returncode == 0 else None


OLD, NEW = _image("5.0.0"), _image("5.1.1")
needs_docker = pytest.mark.skipif(not (OLD and NEW), reason="Docker or demo images not available")


def _req(version: str, digest: str) -> DeployRequest:
    t = parse_targets(TARGET)["e2e"]
    return DeployRequest(
        deployment_id=str(uuid.uuid4()),
        environment="e2e",
        agent="customer-service",
        version=version,
        artifact_digest=digest,
        artifact={},
        target_name="e2e",
        target=t,
        config_ref=config_ref("e2e", t),
    )


@pytest.fixture
def adapter():
    a = DockerLocalAdapter()
    yield a
    for name in ("agentrel-e2e-adapter", "agentrel-e2e-adapter-prev"):
        subprocess.run(["docker", "rm", "--force", name], capture_output=True, check=False)


@needs_docker
def test_deploy_swap_and_identity_checks_on_real_docker(adapter):
    assert OLD and NEW
    first = _req("5.0.0", OLD)
    res = adapter.deploy(first)
    assert res.endpoint == "http://127.0.0.1:18190"
    h = adapter.health(first)
    assert h.status == "healthy", h.details
    assert h.details["image"] == OLD and h.details["agent_health"]["variant"] == "v1"

    # hardening is applied by the engine, not only requested
    fmt = "{{.HostConfig.ReadonlyRootfs}} {{.HostConfig.CapDrop}} {{json .HostConfig.PortBindings}}"
    out = subprocess.run(
        ["docker", "inspect", "--format", fmt, "agentrel-e2e-adapter"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert out.startswith("true [ALL]") and '"HostIp":"127.0.0.1"' in out

    # replacing the container: the old deployment's health check now fails (different image)
    second = _req("5.1.1", NEW)
    adapter.deploy(second)
    assert adapter.health(second).status == "healthy"
    stale = adapter.health(first, timeout_s=0)
    assert stale.status == "unhealthy" and "different image" in stale.details["reason"]
    r = httpx.post(
        "http://127.0.0.1:18190/invoke",
        json={"message": "merhaba", "session_id": "e2e", "variant": "v1"},
        timeout=10,
    )
    assert r.status_code == 409  # the 5.1.1 image only serves its own variant

    # an image is only deployed as the version it is labelled with
    with pytest.raises(DeployError, match="labels"):
        adapter.deploy(replace(second, version="9.9.9", deployment_id=str(uuid.uuid4())))
    with pytest.raises(DeployError, match="not present"):
        adapter.verify_artifact(_req("5.1.1", "sha256:" + "0" * 64))
    # a failed deploy leaves the serving container in place
    assert adapter.health(second, timeout_s=0).status == "healthy"
