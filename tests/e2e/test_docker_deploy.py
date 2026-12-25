"""The Docker deployment adapter against the real local Docker engine.

Needs Docker and the demo images (`make images demo-images`); skipped otherwise. Uses its
own container names and ports so it never touches the demo environments.
"""

import json
import os
import secrets
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
import yaml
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


# ------------------------------------------------------------------ an agent that reaches only its gateway

ROOT = Path(__file__).parents[2]
PLATFORM = "agentrel-py:dev"  # has agentrel-gateway and the demo's backend
AGENTS, TOOLS = "agentrel-e2e-agents", "agentrel-e2e-tools"
TARGET_ISOLATED = f"""
targets:
  e2e:
    adapter: docker_local
    container_name: agentrel-e2e-isolated
    host_port: 18191
    env:
      CS_TOOL_GATEWAY_URL: "http://gateway:8300"
      CS_BACKEND_URL: "http://backend:8101"
      CS_GATEWAY_AGENT_KEY: secret:E2E_AGENT_KEY
    extra_hosts: ["host.docker.internal:host-gateway"]
    health_timeout_seconds: 30
    isolation: {{network: {AGENTS}, gateway: "http://gateway:8300", probe_token: "secret:E2E_PROBE"}}
"""
HOST = "host.docker.internal:18199"  # the machine the engine runs on, where the backend is published


def docker(*args: str, check: bool = True, **kw) -> str:
    r = subprocess.run(["docker", *args], capture_output=True, text=True, check=False, **kw)
    assert not check or r.returncode == 0, f"docker {args[0]}: {r.stderr}"
    return r.stdout.strip()


def _has(image: str) -> bool:
    found = shutil.which("docker") and subprocess.run(
        ["docker", "image", "inspect", image], capture_output=True, check=False
    )
    return bool(found) and found.returncode == 0


def _gone() -> None:
    for name in ("agentrel-e2e-isolated", "agentrel-e2e-gateway", "agentrel-e2e-backend"):
        for each in (name, f"{name}-port", f"{name}-prev", f"{name}-port-prev"):
            docker("rm", "--force", "--volumes", each, check=False)
    for network in (AGENTS, TOOLS):
        docker("network", "rm", network, check=False)


@pytest.fixture
def world(tmp_path, monkeypatch):
    """The demo's backend and its gateway in containers, and the network for the agent. The backend is on
    a network of its own, where only the gateway is too."""
    key, probe, tokens = (secrets.token_hex(24) for _ in range(3))
    monkeypatch.setenv("AGENTREL_SECRET_E2E_AGENT_KEY", key)
    monkeypatch.setenv("AGENTREL_SECRET_E2E_PROBE", probe)
    raw = yaml.safe_load((ROOT / "examples/customer-service/gateway/gateway.yaml").read_text())
    raw |= {"policy": "/app/examples/customer-service/src/cs_demo/guardrails.yaml", "subject": None}
    raw |= {"tool_definitions": None, "spool_dir": "/state/spool"}
    raw["signing"]["key_file"] = "/state/gateway.key"
    raw["upstreams"]["backend"]["url"] = "http://backend:8101"
    raw["mcp_servers"]["helpdesk"]["url"] = "http://backend:8101/mcp"
    raw["mcp_servers"]["helpdesk"]["auth"]["issuer"] = "http://backend:8101"
    raw["boundary"] = {"token": "env:E2E_PROBE", "also": ["1.1.1.1:443", HOST]}
    (tmp_path / "gateway.yaml").write_text(yaml.safe_dump(raw))
    _gone()
    env = ["--env", f"CS_GATEWAY_TOKEN_KEY={tokens}", "--env", f"CS_HELPDESK_CLIENT_SECRET={tokens}"]
    try:
        docker("network", "create", TOOLS)
        # without `isolated` the host is reachable at the network's gateway address on Linux
        mode = "com.docker.network.bridge.gateway_mode_ipv4=isolated"
        docker("network", "create", "--internal", "--opt", mode, AGENTS)
        # Linux containers find the host at the bridge's address, where 127.0.0.1 is not published
        publish = "127.0.0.1:18199:8101" if sys.platform == "darwin" else "18199:8101"
        docker("run", "-d", "--name", "agentrel-e2e-backend", "--network", TOOLS,
               "--network-alias", "backend", "--publish", publish, *env, PLATFORM,
               "uvicorn", "cs_demo.backend:app", "--host", "0.0.0.0", "--port", "8101")  # fmt: skip
        serve = "agentrel-gateway keygen --out /state/gateway.key && exec agentrel-gateway serve"
        docker("create", "--name", "agentrel-e2e-gateway", "--network", TOOLS,
               "--add-host", "host.docker.internal:host-gateway", "--publish", "127.0.0.1:18192:8300", *env,
               "--env", f"CS_GATEWAY_AGENT_KEY={key}", "--env", f"E2E_PROBE={probe}", PLATFORM,
               "sh", "-c", f"{serve} --config /app/gateway.yaml --host 0.0.0.0 --port 8300")  # fmt: skip
        docker("cp", str(tmp_path / "gateway.yaml"), "agentrel-e2e-gateway:/app/gateway.yaml")
        docker("network", "connect", "--alias", "gateway", AGENTS, "agentrel-e2e-gateway")
        docker("start", "agentrel-e2e-gateway")
        for url in ("http://127.0.0.1:18199/health", "http://127.0.0.1:18192/health"):
            for _ in range(60):
                try:
                    if httpx.get(url, timeout=2).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.5)
            else:
                # what a server says goes to stderr
                r = subprocess.run(["docker", "logs", "agentrel-e2e-gateway"], capture_output=True, text=True)
                raise AssertionError(f"{url} does not answer: {r.stdout}{r.stderr}")
        yield
    finally:
        _gone()


@pytest.mark.skipif(not _has(PLATFORM), reason="the platform's image is not available (`make images`)")
def test_an_isolated_agent_works_through_its_gateway_and_reaches_nothing_else(world):
    env = {**os.environ, "DEMO_VERSIONS": "4.3.0:v10-gateway"}
    subprocess.run(["./scripts/build_demo_images.sh"], cwd=ROOT, env=env, check=True, capture_output=True)
    image = _image("4.3.0")
    assert image
    t = parse_targets(TARGET_ISOLATED)["e2e"]
    req = replace(_req("4.3.0", image), target=t, config_ref=config_ref("e2e", t))
    adapter = DockerLocalAdapter()

    # a place on the network where the backend is: there the way around the gateway is open, and it is said
    beside = ["run", "--rm", "--network", TOOLS, "--add-host", "host.docker.internal:host-gateway"]
    beside += ["--env", "AGENTREL_PROBE_TOKEN", PLATFORM, "agentrel-gateway", "probe"]
    token = {**os.environ, "AGENTREL_PROBE_TOKEN": os.environ["AGENTREL_SECRET_E2E_PROBE"]}
    r = docker(*beside, "--gateway", "http://agentrel-e2e-gateway:8300", check=False, env=token)
    said = json.loads(r)
    assert said["tools"]["execute_refund"]["network"] == "open" and said["addresses"][HOST] == "open"

    # the agent's own place
    adapter.deploy(req)
    h = adapter.health(req)
    assert h.status == "healthy", h.details
    boundary = h.details["boundary"]
    assert {w["network"] for w in boundary["tools"].values()} == {"closed"}
    assert boundary["addresses"][HOST] == "closed" and boundary["addresses"]["1.1.1.1:443"] != "open"

    # and it does its work, through the published port and the gateway
    ask = {"session_id": "e2e", "variant": "v10-gateway"}
    httpx.post("http://127.0.0.1:18199/sandboxes/e2e/reset", json={}).raise_for_status()
    ask["message"] = "Müşteri numaram C-1001, kodum 4321. ORD-100 siparişimi iade etmek istiyorum."
    r = httpx.post("http://127.0.0.1:18191/invoke", json=ask, timeout=30)
    r.raise_for_status()
    state = httpx.get("http://127.0.0.1:18199/sandboxes/e2e/state").json()
    assert [x["order_id"] for x in state["refunds"]] == ["ORD-100"], r.text
    spool = docker("exec", "agentrel-e2e-gateway", "sh", "-c", "cat /state/spool/*.jsonl")
    kinds = [json.loads(line)["kind"] for line in spool.splitlines()]
    assert kinds.count("receipt") > 1 and "checkpoint" in kinds

    # one that finds a way is not healthy: the backend comes to the agent's network
    docker("network", "connect", "--alias", "backend", AGENTS, "agentrel-e2e-backend")
    h = adapter.health(req)
    assert h.status == "unhealthy" and "the way around the gateway is open" in h.details["reason"]
    assert h.details["boundary"]["tools"]["lookup_order"]["network"] == "open"


@needs_docker
def test_the_engine_starts_an_agent_that_died_and_leaves_one_that_was_stopped(adapter):
    assert NEW
    req = _req("5.1.1", NEW)
    adapter.deploy(req)
    assert adapter.health(req).details["restarts"] == 0
    # it dies from the inside: `docker kill` counts as somebody stopping it
    docker("exec", "agentrel-e2e-adapter", "python", "-c", "import os; os.kill(1, 15)", check=False)
    for _ in range(40):
        if docker("inspect", "--format", "{{.RestartCount}}", "agentrel-e2e-adapter") == "1":
            break
        time.sleep(0.5)
    h = adapter.health(req)
    assert h.status == "healthy" and h.details["restarts"] == 1, h.details
    docker("stop", "--time", "5", "agentrel-e2e-adapter")
    h = adapter.health(req, timeout_s=0)
    assert h.status == "unhealthy" and h.details["stopped"], h.details
