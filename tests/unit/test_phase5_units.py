"""Phase 5 units: deployment lifecycle, target validation, Docker argv hardening, manifest
adapter, adapter retargeting, artifact provenance rule, pinned demo images."""

import json
import uuid

import pytest
from agentrel_api.modules.deployments.adapters.base import DeployError, DeployRequest
from agentrel_api.modules.deployments.adapters.docker_local import run_args
from agentrel_api.modules.deployments.adapters.manifest import ManifestAdapter
from agentrel_api.modules.deployments.lifecycle import (
    DEPLOYMENT_STATES,
    IN_PROGRESS,
    TERMINAL,
    InvalidTransition,
    check_transition,
)
from agentrel_api.modules.deployments.service import retarget_adapter_config
from agentrel_api.modules.deployments.targets import (
    TargetConfigError,
    config_ref,
    describe,
    parse_targets,
    resolve_secrets,
)
from agentrel_api.modules.policies.engine import PolicyContext, evaluate_policy
from agentrel_api.modules.policies.schema import PolicyDefinition

IMG = "sha256:" + "e" * 64

TARGETS = """
targets:
  local-test:
    adapter: docker_local
    container_name: agentrel-cs-test
    host_port: 18120
    require_labels: {org.agentrel.agent: customer-service}
    env:
      CS_BACKEND_URL: http://host.docker.internal:8101
      CS_GATEWAY_TOKEN_KEY: secret:UNIT_TEST_GATEWAY_KEY
    extra_hosts: ["host.docker.internal:host-gateway"]
  onprem:
    adapter: manifest
    registry: registry.example.test/agents
    require_labels: {org.agentrel.agent: customer-service}
    env: {CS_GATEWAY_TOKEN_KEY: "secret:UNIT_TEST_GATEWAY_KEY", MODE: strict}
"""


def _req(target_name="local-test", **kw):
    t = parse_targets(TARGETS)[target_name]
    base = {
        "deployment_id": str(uuid.uuid4()),
        "environment": "test",
        "agent": "customer-service",
        "version": "5.1.1",
        "artifact_digest": IMG,
        "artifact": {
            "reference": "agentrel/cs-demo-agent:5.1.1",
            "labels": {"org.agentrel.agent": "customer-service", "org.agentrel.version": "5.1.1"},
        },
        "target_name": target_name,
        "target": t,
        "config_ref": config_ref(target_name, t),
        "release": {"id": "r", "decision": "PASS", "evidence_digest": "sha256:x"},
    }
    base.update(kw)
    return DeployRequest(**base)


# ------------------------------------------------------------------------------ lifecycle


def test_lifecycle_follows_the_specified_path():
    path = [
        "CREATED",
        "EVALUATING",
        "APPROVED",
        "DEPLOYING",
        "DEPLOYED",
        "HEALTHY",
        "ROLLING_BACK",
        "ROLLED_BACK",
    ]
    for a, b in zip(path, path[1:], strict=False):
        check_transition(a, b)
    for outcome in ("BLOCKED", "REVIEW_REQUIRED"):
        check_transition("EVALUATING", outcome)
    assert {"BLOCKED", "REVIEW_REQUIRED", "FAILED", "ROLLED_BACK", "SUPERSEDED"} == set(TERMINAL)
    assert set(IN_PROGRESS) <= set(DEPLOYMENT_STATES)


@pytest.mark.parametrize(
    "a,b",
    [
        ("CREATED", "DEPLOYING"),  # skipping the gate
        ("EVALUATING", "DEPLOYING"),
        ("BLOCKED", "APPROVED"),  # a blocked request is final
        ("REVIEW_REQUIRED", "APPROVED"),  # review completes on the release, then a new request
        ("ROLLED_BACK", "HEALTHY"),
        ("APPROVED", "HEALTHY"),
        ("SUPERSEDED", "ROLLING_BACK"),
    ],
)
def test_lifecycle_refuses_shortcuts(a, b):
    with pytest.raises(InvalidTransition):
        check_transition(a, b)


# ------------------------------------------------------------------------------ targets


def test_targets_parse_and_describe_without_secret_values(monkeypatch):
    targets = parse_targets(TARGETS)
    d = describe("local-test", targets["local-test"])
    assert d["endpoint"] == "http://127.0.0.1:18120"
    assert d["secret_env"] == ["CS_GATEWAY_TOKEN_KEY"] and d["env"] == ["CS_BACKEND_URL"]
    with pytest.raises(TargetConfigError, match="UNIT_TEST_GATEWAY_KEY"):
        resolve_secrets(targets["local-test"])
    monkeypatch.setenv("AGENTREL_SECRET_UNIT_TEST_GATEWAY_KEY", "s3cr3t-value")
    assert resolve_secrets(targets["local-test"]) == {"CS_GATEWAY_TOKEN_KEY": "s3cr3t-value"}
    assert "s3cr3t-value" not in json.dumps(d) and "s3cr3t-value" not in config_ref(
        "x", targets["local-test"]
    )


def test_config_ref_changes_with_configuration():
    a = parse_targets(TARGETS)["local-test"]
    b = parse_targets(TARGETS.replace("18120", "18121"))["local-test"]
    assert config_ref("local-test", a) == config_ref("local-test", parse_targets(TARGETS)["local-test"])
    assert config_ref("local-test", a) != config_ref("local-test", b)


@pytest.mark.parametrize(
    "patch",
    [
        ("container_name: agentrel-cs-test", "container_name: 'x --privileged'"),
        ("container_name: agentrel-cs-test", "container_name: 'a;rm'"),
        ("host_port: 18120", "host_port: 80"),
        ("CS_BACKEND_URL: http://host.docker.internal:8101", "cs-backend: x"),
        ("CS_BACKEND_URL: http://host.docker.internal:8101", 'CS_BACKEND_URL: "a\\nb"'),
        ('extra_hosts: ["host.docker.internal:host-gateway"]', 'extra_hosts: ["evil --net=host"]'),
        (
            "require_labels: {org.agentrel.agent: customer-service}",
            "require_labels: {org.agentrel.version: '1'}",
        ),
        ("    adapter: docker_local", "    adapter: docker_local\n    privileged: true"),
        ("    adapter: docker_local", "    adapter: kubernetes"),
    ],
)
def test_targets_reject_unsafe_configuration(patch):
    with pytest.raises(TargetConfigError):
        parse_targets(TARGETS.replace(*patch, 1))


# ------------------------------------------------------------------------------ docker argv


def test_docker_run_args_are_hardened_and_never_carry_secret_values():
    req = _req()
    args = run_args(req, req.target)
    joined = " ".join(args)
    assert args[0] == "run" and args[-1] == IMG
    assert "--publish 127.0.0.1:18120:8100" in joined
    for flag in ("--cap-drop ALL", "--security-opt no-new-privileges", "--read-only", "--pids-limit 256"):
        assert flag in joined
    assert "--privileged" not in joined and "docker.sock" not in joined
    # the secret goes by name only; docker reads the value from the client environment
    i = args.index("CS_GATEWAY_TOKEN_KEY")
    assert args[i - 1] == "--env"
    assert "CS_BACKEND_URL=http://host.docker.internal:8101" in args
    assert f"org.agentrel.deployment={req.deployment_id}" in args
    # the spans name the version that runs, unless the target sets the attributes itself
    assert f"OTEL_RESOURCE_ATTRIBUTES=service.version={req.version}" in args


@pytest.mark.parametrize(
    "kw",
    [
        {"artifact_digest": "agentrel/cs-demo-agent:latest"},  # tags are mutable: never deployed
        {"artifact_digest": "sha256:" + "E" * 64},
        {"deployment_id": "x; docker rm"},
        {"environment": "Prod --rm"},
        {"version": "1.0,deployment.environment=prod"},
    ],
)
def test_docker_run_args_refuse_unvalidated_values(kw):
    req = _req(**kw)
    with pytest.raises(DeployError):
        run_args(req, req.target)


# ------------------------------------------------------------------------------ manifest


def test_manifest_adapter_pins_digest_and_never_claims_health(tmp_path):
    a = ManifestAdapter(root=str(tmp_path))
    req = _req("onprem", environment="acme")
    res = a.deploy(req)
    m = json.loads((tmp_path / "acme" / f"{req.deployment_id}.json").read_text())
    assert m["image"] == f"registry.example.test/agents/cs-demo-agent@{IMG}"
    assert m["secret_env"] == ["CS_GATEWAY_TOKEN_KEY"] and m["env"] == {"MODE": "strict"}
    assert m["release"]["decision"] == "PASS"
    assert res.endpoint is None and res.details["manifest_digest"].startswith("sha256:")
    assert a.health(req).status == "not_observable"
    wrong = _req(
        "onprem", artifact={"labels": {"org.agentrel.agent": "other", "org.agentrel.version": "5.1.1"}}
    )
    with pytest.raises(DeployError, match="labels"):
        a.deploy(wrong)


# ------------------------------------------------------------------------------ retarget


def test_retarget_moves_agent_endpoints_only():
    cfg = {
        "type": "http",
        "endpoint": "http://localhost:8100/invoke",
        "health_check": {"url": "http://localhost:8100/health", "headers": {"X": "1"}},
        "state": {"reset": {"url": "http://localhost:8101/sandboxes/{{session.id}}/reset"}},
    }
    out = retarget_adapter_config(cfg, {"endpoint": "http://127.0.0.1:18120"})
    assert out["endpoint"] == "http://127.0.0.1:18120/invoke"
    assert out["health_check"] == {"url": "http://127.0.0.1:18120/health", "headers": {"X": "1"}}
    assert out["state"] == cfg["state"]
    assert cfg["endpoint"] == "http://localhost:8100/invoke"  # input untouched
    assert retarget_adapter_config(cfg, None) is cfg


# ------------------------------------------------------------------------------ provenance rule


def _metrics():
    from tests.unit.test_policy_gate import metrics  # shared fixture builder

    return metrics()


def _ctx(prov):
    return PolicyContext(
        agent_risk_level="high",
        release_artifact_digest=IMG,
        version_artifact_digest=IMG,
        release_agent_version_id="v",
        runs=[
            {
                "id": "r1",
                "status": "completed",
                "agent_version_id": "v",
                "total": 1,
                "terminal": 1,
                "provenance": prov,
            }
        ],
    )


def _prov_rule(policy_yaml_release, prov):
    p = PolicyDefinition.model_validate({"id": "p", "risk_level": "high", "release": policy_yaml_release})
    rules = {r.rule: r for r in evaluate_policy(p, _metrics(), _ctx(prov))}
    return rules.get("artifact_provenance")


@pytest.mark.parametrize(
    "prov,status",
    [
        ({"deployment_id": "d", "artifact_digest": IMG, "served_whole_run": True}, "PASS"),
        (None, "MISSING_EVIDENCE"),
        ({"deployment_id": "d", "artifact_digest": "sha256:" + "f" * 64, "served_whole_run": True}, "FAIL"),
        ({"deployment_id": "d", "artifact_digest": IMG, "served_whole_run": False}, "FAIL"),
    ],
)
def test_artifact_provenance_rule(prov, status):
    r = _prov_rule({"require_artifact_provenance": True}, prov)
    assert r is not None and r.status == status and r.severity == "critical"
    assert _prov_rule({}, prov) is None  # opt-in per policy


# ------------------------------------------------------------------------------ pinned image


def test_pinned_variant_refuses_other_behaviour(monkeypatch):
    from cs_demo import agent as cs_agent
    from fastapi import HTTPException

    monkeypatch.setattr(cs_agent, "PINNED_VARIANT", "v3-fixed")
    monkeypatch.setattr(cs_agent, "BUILD_VERSION", "5.1.1")
    assert cs_agent._variant("v3-fixed", None) == cs_agent.VARIANTS["v3-fixed"]
    for name, ov in (("v2-approval-bypass", None), ("v3-fixed", {"verify_customer": False})):
        with pytest.raises(HTTPException) as exc:
            cs_agent._variant(name, ov)
        assert exc.value.status_code == 409
    assert cs_agent.health() == {"status": "ok", "variant": "v3-fixed", "version": "5.1.1"}
