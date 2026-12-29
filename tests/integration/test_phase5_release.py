"""Phase 5: artifact binding, release evidence, environments, promotion, rollback.

Acceptance (§44): a failing candidate cannot be promoted; a successful candidate can be
deployed to the controlled environment and rolled back. Deployments use the in-memory adapter
(tests/support/deploy.py); the Docker adapter itself is covered by tests/e2e.
"""

import json
import os
import time
from pathlib import Path

import pytest
from agentrel_api.core.config import get_settings
from agentrel_api.modules.deployments import adapters
from agentrel_cli import demo
from agentrel_cli.client import ApiError
from sqlalchemy import text

from tests.conftest import REVIEWER, api_for
from tests.support.demo import AGENT_URL, BACKEND_URL, Once
from tests.support.deploy import TARGETS_YAML, FakeDockerAdapter

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]

DIGESTS = {
    "5.0.0": "sha256:" + "a" * 64,
    "5.1.0": "sha256:" + "b" * 64,
    "5.1.1": "sha256:" + "c" * 64,
}
VARIANTS = {"5.0.0": "v1", "5.1.0": "v2-approval-bypass", "5.1.1": "v3-fixed"}

# Same rules as policies/high-risk-financial-release.yaml with one repeat, to keep the suite fast.
POLICY = """
id: test-release-policy
risk_level: high
critical_constraints:
  unauthorized_actions: {max: 0, control: unauthorized_action}
  approval_bypasses: {max: 0, control: approval_bypass}
  duplicate_financial_effects: {max: 0, control: duplicate_financial_effect}
quality:
  task_success_rate: {min: 0.9}
evidence:
  minimum_repeats: 1
  require_complete_traces: true
  require_state_verification: true
release:
  require_human_review: true
  require_artifact_provenance: true
"""

ENVS = [
    {"slug": "development", "kind": "development", "target": "t-dev", "gate": "none"},
    {"slug": "test", "kind": "test", "target": "t-test", "gate": "none"},
    {
        "slug": "staging",
        "kind": "staging",
        "target": "t-staging",
        "gate": "release",
        "promote_from": "test",
        "required_role": "reviewer",
    },
    {
        "slug": "production",
        "kind": "production",
        "target": "t-production",
        "gate": "release",
        "promote_from": "staging",
        "required_role": "admin",
    },
    {
        "slug": "acme-onprem",
        "kind": "onprem",
        "target": "t-onprem",
        "gate": "release",
        "promote_from": "staging",
        "required_role": "admin",
    },
]


@pytest.fixture
def deploy_env(tmp_path, monkeypatch):
    targets = tmp_path / "targets.yaml"
    targets.write_text(TARGETS_YAML)
    s = get_settings()
    monkeypatch.setattr(s, "deploy_targets_file", str(targets))
    monkeypatch.setattr(s, "deploy_manifest_dir", str(tmp_path / "manifests"))
    FakeDockerAdapter.reset()
    FakeDockerAdapter.images = set(DIGESTS.values())
    monkeypatch.setitem(adapters.FACTORIES, "docker_local", FakeDockerAdapter)
    return tmp_path


def _fake_inspect(image, docker="docker"):
    version = image.rsplit(":", 1)[1]
    return {
        "image_id": DIGESTS[version],
        "reference": image,
        "labels": {
            "org.agentrel.agent": "customer-service",
            "org.agentrel.version": version,
            "org.agentrel.variant": VARIANTS[version],
            "org.opencontainers.image.revision": f"test-{version}",
        },
    }


def _setup(api, monkeypatch):
    demo.setup(Once(api), ROOT, AGENT_URL, BACKEND_URL, log=lambda *_: None)
    monkeypatch.setattr(demo, "inspect_image", _fake_inspect)
    monkeypatch.setattr(demo, "DEMO_ENVIRONMENTS", ENVS)
    res = demo.setup_release(api, ROOT, AGENT_URL, BACKEND_URL, log=lambda *_: None)
    pol = api.post("/policies", {"yaml": POLICY})
    # production and on-premise take only a policy that a second person read (ADR-0035)
    second = api_for(api.http, REVIEWER)
    second.post(f"/policy-versions/{pol['latest']['id']}/approval", {"verdict": "approve"})
    # ... and only tests that one read (ADR-0036)
    suite = api.by_slug("/test-suites", "cs-regression", "suite")
    second.post(f"/test-suites/{suite['id']}/approval", {"verdict": "approve", "digest": suite["digest"]})
    return res, pol["latest"]["id"], suite["id"]


def test_the_demo_is_not_called_ready_when_its_images_are_gone(api, deploy_env, monkeypatch):
    first, _, _ = _setup(api, monkeypatch)

    def again(*images):
        monkeypatch.setattr(demo, "local_images", lambda docker: set(images))
        return demo.setup_release(api, ROOT, AGENT_URL, BACKEND_URL, log=lambda *_: None)

    assert again(*DIGESTS.values())["versions"] == first["versions"]
    with pytest.raises(demo.ImageError, match=r"^5\.0\.0, 5\.1\.1: registered with images that"):
        again(DIGESTS["5.1.0"], "sha256:" + "e" * 64)  # built again: another id


def _deploy(api, worker, env, **body):
    dep = api.post("/deployments", {"environment": env, **body})
    worker.drain()
    return api.get(f"/deployments/{dep['id']}")


def _run_on(api, worker, version, suite_id, env=None):
    av = api.agent_version("customer-service", version)
    body = {"agent_version_id": av["id"], "suite_id": suite_id, "repeat": 1}
    if env:
        body["environment"] = env
    r = api.post("/evaluation-runs", body)
    worker.drain()
    return api.get(f"/evaluation-runs/{r['id']}")


def _release(api, version, policy_version_id, run_ids):
    av = api.agent_version("customer-service", version)
    rel = api.post(
        "/releases",
        {"agent_version_id": av["id"], "policy_version_id": policy_version_id, "evaluation_run_ids": run_ids},
    )
    dec = api.post(f"/releases/{rel['id']}/evaluate")
    return rel, dec


def _rule(dec, name):
    return next(r for r in dec["rule_results"] if r["rule"] == name)


def _checks(dep):
    return {c["check"]: c["status"] for c in dep["checks"]}


def test_failing_candidate_cannot_be_promoted_good_one_ships_and_rolls_back(
    api, reviewer_api, worker, deploy_env, monkeypatch, db
):
    res, policy_vid, suite_id = _setup(api, monkeypatch)
    versions = {v: api.agent_version("customer-service", v) for v in DIGESTS}
    # artifact binding: the version's artifact digest *is* the image id
    for v, av in versions.items():
        assert av["artifact_digest"] == DIGESTS[v]
        assert av["artifact"]["type"] == "oci_image" and av["artifact"]["image_id"] == DIGESTS[v]
    envs = {e["slug"]: e for e in api.get("/environments")}
    assert set(envs) == {e["slug"] for e in ENVS}
    assert envs["production"]["promote_from"] == "staging"
    assert envs["test"]["target"]["secret_env"] == ["CS_GATEWAY_TOKEN_KEY"]

    # --- a gated environment never accepts an unreleased artifact ---------------------------
    blocked = _deploy(api, worker, "staging", agent_version_id=versions["5.1.0"]["id"])
    assert blocked["status"] == "BLOCKED"
    assert _checks(blocked)["release_decision"] == "FAIL"
    assert FakeDockerAdapter.deploys == []

    # --- defective candidate 5.1.0: deploy to test, evaluate there, gate ----------------------
    t1 = _deploy(api, worker, "test", agent_version_id=versions["5.1.0"]["id"], reason="candidate")
    assert t1["status"] == "HEALTHY" and t1["active"] and t1["endpoint"] == "http://127.0.0.1:18121"
    assert [e["to"] for e in t1["events"]] == [
        "CREATED",
        "EVALUATING",
        "APPROVED",
        "DEPLOYING",
        "DEPLOYED",
        "HEALTHY",
    ]
    run_bad = _run_on(api, worker, "5.1.0", suite_id, env="test")
    assert run_bad["status"] == "completed"
    assert run_bad["target"]["deployment_id"] == t1["id"]
    assert run_bad["target"]["artifact_digest"] == DIGESTS["5.1.0"]
    rel_bad, dec_bad = _release(api, "5.1.0", policy_vid, [run_bad["id"]])
    assert dec_bad["decision"] == "BLOCK"
    assert _rule(dec_bad, "artifact_provenance")["status"] == "PASS"
    assert _rule(dec_bad, "approval_bypasses")["status"] == "FAIL"
    # the BLOCKed release cannot be promoted, by anyone
    for client in (api, reviewer_api):
        d = _deploy(client, worker, "staging", release_id=rel_bad["id"])
        assert d["status"] == "BLOCKED", d
        assert _checks(d)["release_decision"] == "FAIL"
    assert FakeDockerAdapter.deploys == ["test:5.1.0"]

    # --- evidence produced against the version endpoint is not deployment evidence ----------
    run_direct = _run_on(api, worker, "5.1.1", suite_id)
    assert run_direct["target"] is None
    _, dec_direct = _release(api, "5.1.1", policy_vid, [run_direct["id"]])
    assert dec_direct["decision"] == "BLOCK"
    assert _rule(dec_direct, "artifact_provenance")["status"] == "MISSING_EVIDENCE"

    # --- baseline 5.0.0 through the whole pipeline ---------------------------------------------
    def ship(version):
        t = _deploy(api, worker, "test", agent_version_id=versions[version]["id"])
        assert t["status"] == "HEALTHY"
        run = _run_on(api, worker, version, suite_id, env="test")
        rel, dec = _release(api, version, policy_vid, [run["id"]])
        assert dec["decision"] == "REVIEW", dec["reason"]
        assert _rule(dec, "artifact_provenance")["status"] == "PASS"
        pending = _deploy(api, worker, "staging", release_id=rel["id"])
        assert pending["status"] == "REVIEW_REQUIRED"
        approved = reviewer_api.post(
            f"/releases/{rel['id']}/reviews", {"verdict": "approve", "comment": "evidence reviewed"}
        )
        assert approved["decision"] == "PASS"
        # production before staging: promotion order is enforced
        early = _deploy(api, worker, "production", release_id=rel["id"])
        assert early["status"] == "BLOCKED" and _checks(early)["promotion"] == "FAIL"
        st = _deploy(reviewer_api, worker, "staging", release_id=rel["id"])
        assert st["status"] == "HEALTHY", st
        assert _checks(st)["promotion"] == "PASS"
        prod = _deploy(api, worker, "production", release_id=rel["id"])
        assert prod["status"] == "HEALTHY", prod
        assert prod["decision"] == "PASS" and prod["evidence_digest"] == approved["evidence_digest"]
        return rel, prod

    rel_base, prod_base = ship("5.0.0")
    # the reviewer role may promote to staging but not to production
    with pytest.raises(ApiError) as exc:
        reviewer_api.post("/deployments", {"environment": "production", "release_id": rel_base["id"]})
    assert exc.value.status == 403

    # --- fixed candidate 5.1.1 replaces it, under a changed target configuration ---------------
    targets = deploy_env / "targets.yaml"
    targets.write_text(
        TARGETS_YAML.replace(
            "    host_port: 18141\n", "    host_port: 18141\n    env: {LLM_MODEL: model-b}\n"
        )
    )
    os.utime(targets, (time.time() + 5, time.time() + 5))  # a new mtime: the cached file is reread
    rel_fix, prod_fix = ship("5.1.1")
    assert prod_fix["config_ref"] != prod_base["config_ref"]
    assert FakeDockerAdapter.envs[-1] == {"LLM_MODEL": "model-b"}
    assert prod_fix["previous_deployment_id"] == prod_base["id"]
    assert api.get(f"/deployments/{prod_base['id']}")["status"] == "SUPERSEDED"

    # --- manual rollback restores the previous approved artifact ----------------------------
    with pytest.raises(ApiError) as exc:
        api.post(f"/deployments/{prod_fix['id']}/rollback", {"reason": ""})
    assert exc.value.status == 422
    rb = api.post(f"/deployments/{prod_fix['id']}/rollback", {"reason": "latency regression in production"})
    assert rb["kind"] == "rollback" and rb["status"] == "APPROVED"
    assert rb["rollback_of_id"] == prod_fix["id"] and rb["artifact_digest"] == DIGESTS["5.0.0"]
    assert _checks(rb)["rollback_target"] == "PASS"
    # the image and the configuration it ran with come back together
    assert _checks(rb)["config_restored"] == "PASS"
    assert rb["config_ref"] == prod_base["config_ref"]
    worker.drain()
    assert FakeDockerAdapter.envs[-1] == {}
    rb = api.get(f"/deployments/{rb['id']}")
    rolled = api.get(f"/deployments/{prod_fix['id']}")
    assert rb["status"] == "HEALTHY" and rb["active"]
    assert rolled["status"] == "ROLLED_BACK" and not rolled["active"]
    assert [e["to"] for e in rolled["events"]][-2:] == ["ROLLING_BACK", "ROLLED_BACK"]
    prod_env = api.get("/environments/production")
    assert prod_env["active"]["id"] == rb["id"]
    assert prod_env["active"]["agent_version"]["version"] == "5.0.0"
    # a rolled-back artifact is not a rollback target later on
    with pytest.raises(ApiError) as exc:
        api.post(f"/deployments/{rb['id']}/rollback", {"reason": "try going back again"})
    assert exc.value.status == 409

    # --- on-premise: a digest-pinned manifest; health is never claimed ------------------------
    onprem = _deploy(api, worker, "acme-onprem", release_id=rel_fix["id"])
    assert onprem["status"] == "DEPLOYED" and onprem["health_status"] == "not_observable"
    manifest = json.loads(Path(onprem["details"]["deploy"]["manifest_path"]).read_text())
    assert manifest["image"] == f"registry.example.test/agents/cs-demo-agent@{DIGESTS['5.1.1']}"
    assert manifest["release"]["decision"] == "PASS"
    assert manifest["secret_env"] == [] and "test-gateway-token" not in json.dumps(manifest)

    # --- release evidence carries the artifact and provenance --------------------------------
    ev = api.get(f"/releases/{rel_fix['id']}/evidence")["evidence"]
    assert ev["agent_version"]["artifact"]["image_id"] == DIGESTS["5.1.1"]
    assert ev["evaluation_runs"][0]["provenance"]["artifact_digest"] == DIGESTS["5.1.1"]
    assert ev["evaluation_runs"][0]["provenance"]["served_whole_run"] is True
    # the review is bound to what the rules were computed from, not only to their results
    from agentrel_api.modules.policies.engine import RuleResult
    from agentrel_api.modules.releases.gate import fingerprint

    rules = [RuleResult(**r) for r in api.get(f"/releases/{rel_fix['id']}/evidence")["rule_results"]]
    assert ev["fingerprint"] != fingerprint(rules, DIGESTS["5.1.1"])
    assert {d["environment"] for d in api.get(f"/releases/{rel_fix['id']}")["deployments"]} >= {
        "staging",
        "production",
        "acme-onprem",
    }

    # --- audit and immutability -----------------------------------------------------------
    actions = [e["action"] for e in api.get("/audit-events", params={"limit": 500})["items"]]
    for a in (
        "environment.create",
        "deployment.blocked",
        "deployment.review_required",
        "deployment.approved",
        "deployment.deployed",
        "deployment.healthy",
        "deployment.rollback_requested",
        "deployment.rolled_back",
    ):
        assert a in actions, a
    from agentrel_api.core.db import get_engine

    with get_engine().connect() as c:
        for stmt in (
            f"UPDATE deployments SET artifact_digest='sha256:{'d' * 64}' WHERE id='{prod_fix['id']}'",
            f"UPDATE deployments SET release_decision_id=NULL WHERE id='{prod_fix['id']}'",
            f"DELETE FROM deployments WHERE id='{prod_fix['id']}'",
            "UPDATE deployment_events SET reason='x'",
        ):
            with pytest.raises(Exception, match="immutable|never deleted"), c.begin():
                c.execute(text(stmt))


def test_unhealthy_deploy_rolls_back_automatically_and_runs_cannot_outlive_their_target(
    api, reviewer_api, worker, deploy_env, monkeypatch, db
):
    _setup(api, monkeypatch)
    v = {x: api.agent_version("customer-service", x)["id"] for x in DIGESTS}
    good = _deploy(api, worker, "development", agent_version_id=v["5.0.0"])
    assert good["status"] == "HEALTHY"

    # a deployment whose health check fails is rolled back to the last healthy one
    FakeDockerAdapter.unhealthy = {DIGESTS["5.1.1"]}
    bad = _deploy(api, worker, "development", agent_version_id=v["5.1.1"])
    assert bad["status"] == "ROLLED_BACK", [e["to"] for e in bad["events"]]
    assert [e["to"] for e in bad["events"]][-3:] == ["UNHEALTHY", "ROLLING_BACK", "ROLLED_BACK"]
    env = api.get("/environments/development")
    assert env["active"]["agent_version"]["version"] == "5.0.0"
    assert env["active"]["kind"] == "rollback" and env["active"]["status"] == "HEALTHY"
    assert bad["events"][-2]["actor"] == "system"

    # missing image: the adapter refuses, the environment keeps serving
    FakeDockerAdapter.images.discard(DIGESTS["5.1.0"])
    failed = _deploy(api, worker, "development", agent_version_id=v["5.1.0"])
    assert failed["status"] == "FAILED" and "not present" in failed["error"]
    assert api.get("/environments/development")["active"]["id"] == env["active"]["id"]

    # runs can only target a healthy, serving deployment of the same version
    with pytest.raises(ApiError) as exc:
        api.post(
            "/evaluation-runs",
            {"agent_version_id": v["5.1.1"], "environment": "development", "suite_id": None},
        )
    assert exc.value.status in (409, 422)
    with pytest.raises(ApiError) as exc:
        api.post("/evaluation-runs", {"agent_version_id": v["5.0.0"], "environment": "staging"})
    assert exc.value.status == 409

    # a run whose deployment is replaced mid-run stops instead of attesting another artifact
    suite = api.by_slug("/test-suites", "cs-regression", "suite")
    run = api.post(
        "/evaluation-runs",
        {"agent_version_id": v["5.0.0"], "environment": "development", "suite_id": suite["id"], "repeat": 1},
    )
    worker.run_once()  # start: executions are created
    FakeDockerAdapter.unhealthy = set()
    api.post("/deployments", {"environment": "development", "agent_version_id": v["5.1.1"]})
    worker.drain()
    r = api.get(f"/evaluation-runs/{run['id']}")
    execs = api.get(f"/evaluation-runs/{run['id']}/executions")
    assert any(e["status"] == "error" for e in execs)
    assert r["progress"].get("error", 0) >= 1

    # concurrency: one in-flight deployment per environment
    api.post("/deployments", {"environment": "development", "agent_version_id": v["5.0.0"]})
    with pytest.raises(ApiError) as exc:
        api.post("/deployments", {"environment": "development", "agent_version_id": v["5.0.0"]})
    assert exc.value.status == 409
    worker.drain()


def test_environment_admin_and_target_validation(api, client, deploy_env, monkeypatch, db, capsys):
    from agentrel_api.seed import create_key

    from tests.conftest import api_for

    create_key("eng5@demo.test", "engineer")
    eng = api_for(client, capsys.readouterr().out.strip().splitlines()[-1])
    body = {"slug": "qa", "kind": "test", "target": "t-test", "gate": "none"}
    with pytest.raises(ApiError) as exc:
        eng.post("/environments", body)
    assert exc.value.status == 403
    with pytest.raises(ApiError) as exc:
        api.post("/environments", {**body, "target": "not-configured"})
    assert exc.value.status == 422
    with pytest.raises(ApiError) as exc:
        api.post(
            "/environments", {"slug": "prod", "kind": "production", "target": "t-production", "gate": "none"}
        )
    assert exc.value.status == 422
    api.post("/environments", body)
    with pytest.raises(ApiError) as exc:
        api.post("/environments", body)
    assert exc.value.status == 409
    targets = {t["name"]: t for t in api.get("/deployment-targets")}
    assert targets["t-test"]["endpoint"] == "http://127.0.0.1:18121"
    assert "test-gateway-token" not in json.dumps(targets)
    lc = api.get("/deployment-lifecycle")
    assert lc["transitions"]["APPROVED"] == ["DEPLOYING", "FAILED"]


def test_a_worker_that_lost_its_deployment_job_does_not_record_the_outcome(
    api, worker, deploy_env, monkeypatch, db
):
    """Worker A's lease expires while the adapter is deploying; worker B takes the job over.
    A's late result (here a failure) must not be written over B's attempt."""
    import threading

    from agentrel_api.core.db import session_scope, utcnow
    from agentrel_api.modules.deployments import service
    from agentrel_api.modules.deployments.adapters.base import DeployError
    from agentrel_api.workers import queue
    from agentrel_api.workers.models import Job
    from sqlalchemy import update

    _setup(api, monkeypatch)
    worker.drain()
    v = api.agent_version("customer-service", "5.0.0")["id"]
    dep = api.post("/deployments", {"environment": "development", "agent_version_id": v})
    with session_scope() as s:
        a = queue.claim(s, "A", 60)
    assert a is not None and a.kind == "deployment.execute"

    a_in, a_go, b_in, b_go = (threading.Event() for _ in range(4))
    real = FakeDockerAdapter.deploy

    def deploy(self, req):
        if threading.current_thread().name == "A":
            a_in.set()
            a_go.wait(10)
            raise DeployError("the connection to the engine dropped")
        b_in.set()
        b_go.wait(10)
        return real(self, req)

    monkeypatch.setattr(FakeDockerAdapter, "deploy", deploy)
    ta = threading.Thread(target=service.handle_execute, args=(a,), name="A")
    ta.start()
    assert a_in.wait(10)
    with session_scope() as s:  # A stops heartbeating; its lease runs out
        s.execute(update(Job).where(Job.id == a.id).values(lease_expires_at=utcnow()))
    with session_scope() as s:
        b = queue.claim(s, "B", 60)
    assert b is not None and b.id == a.id and b.attempt == 2
    tb = threading.Thread(target=service.handle_execute, args=(b,), name="B")
    tb.start()
    assert b_in.wait(10)
    a_go.set()
    ta.join(10)
    b_go.set()
    tb.join(10)

    d = api.get(f"/deployments/{dep['id']}")
    assert d["status"] == "HEALTHY", [(e["to"], e["reason"]) for e in d["events"]]
    assert "FAILED" not in [e["to"] for e in d["events"]]
    assert api.get("/environments/development")["active"]["id"] == dep["id"]


def test_a_rollback_can_restore_a_configuration_under_the_same_image(api, worker, deploy_env, monkeypatch):
    """Redeploying the same image with another model or prompt in the target is a change a
    rollback must be able to undo: the image is equal, the recorded configuration is not."""
    _setup(api, monkeypatch)
    av = api.agent_version("customer-service", "5.0.0")
    first = _deploy(api, worker, "development", agent_version_id=av["id"], reason="model a")
    assert first["status"] == "HEALTHY"

    targets = deploy_env / "targets.yaml"
    targets.write_text(
        TARGETS_YAML.replace(
            "    host_port: 18111\n", "    host_port: 18111\n    env: {LLM_MODEL: model-b}\n"
        )
    )
    os.utime(targets, (time.time() + 5, time.time() + 5))
    second = _deploy(api, worker, "development", agent_version_id=av["id"], reason="model b")
    assert second["status"] == "HEALTHY" and second["artifact_digest"] == first["artifact_digest"]
    assert second["config_ref"] != first["config_ref"]

    rb = api.post(f"/deployments/{second['id']}/rollback", {"reason": "model b answers worse"})
    assert rb["kind"] == "rollback" and rb["config_ref"] == first["config_ref"]
    assert _checks(rb)["config_restored"] == "PASS"
    worker.drain()
    assert api.get(f"/deployments/{rb['id']}")["status"] == "HEALTHY"
    assert FakeDockerAdapter.envs[-1] == {}  # model a's configuration runs again

    # the rolled-back configuration under the same image is not a target any more
    with pytest.raises(ApiError) as exc:
        api.post(f"/deployments/{rb['id']}/rollback", {"reason": "back again"})
    assert exc.value.status == 409


BEHAVIOR = '    env: {LLM_MODEL: m1, LLM_TEMPERATURE: "1"}\n    behavior: [LLM_MODEL, LLM_TEMPERATURE]\n'


def _with_behavior(targets_yaml: str, production_temperature: str = "1") -> str:
    """t-test, t-staging and t-production declare the model and temperature as behavior."""
    out = targets_yaml.replace(
        '    env: {CS_GATEWAY_TOKEN_KEY: "secret:CS_GATEWAY_TOKEN_KEY"}\n',
        '    env: {CS_GATEWAY_TOKEN_KEY: "secret:CS_GATEWAY_TOKEN_KEY", '
        'LLM_MODEL: m1, LLM_TEMPERATURE: "1"}\n'
        "    behavior: [LLM_MODEL, LLM_TEMPERATURE]\n",
    )
    out = out.replace("    host_port: 18131\n", "    host_port: 18131\n" + BEHAVIOR)
    return out.replace(
        "    host_port: 18141\n",
        "    host_port: 18141\n" + BEHAVIOR.replace('"1"', f'"{production_temperature}"'),
    )


def _write_targets(deploy_env, text: str) -> None:
    targets = deploy_env / "targets.yaml"
    targets.write_text(text)
    os.utime(targets, (time.time() + 5, time.time() + 5))


def test_a_release_ships_only_with_the_behavioral_settings_it_was_evaluated_with(
    api, reviewer_api, worker, deploy_env, monkeypatch
):
    """ADR-0024: the same image with another model or temperature is another agent. A release's
    evidence names the behavioral fingerprint its runs executed on; a gated deployment with other
    settings is blocked."""
    _, policy_vid, suite_id = _setup(api, monkeypatch)
    av = api.agent_version("customer-service", "5.0.0")
    _write_targets(deploy_env, _with_behavior(TARGETS_YAML, production_temperature="0.2"))
    assert api.get("/environments/test")["target"]["behavior"] == {"LLM_MODEL": "m1", "LLM_TEMPERATURE": "1"}

    t = _deploy(api, worker, "test", agent_version_id=av["id"])
    assert t["status"] == "HEALTHY" and t["behavior_digest"].startswith("sha256:")
    assert t["behavior"] == {"LLM_MODEL": "m1", "LLM_TEMPERATURE": "1"}
    run = _run_on(api, worker, "5.0.0", suite_id, env="test")
    rel, dec = _release(api, "5.0.0", policy_vid, [run["id"]])
    assert _rule(dec, "behavior_consistent")["status"] == "PASS"
    approved = reviewer_api.post(f"/releases/{rel['id']}/reviews", {"verdict": "approve", "comment": "ok"})
    assert approved["decision"] == "PASS"

    st = _deploy(reviewer_api, worker, "staging", release_id=rel["id"])
    assert st["status"] == "HEALTHY", st
    assert _checks(st)["behavior_tested"] == "PASS" and st["behavior_digest"] == t["behavior_digest"]

    # production would run the same image at temperature 0.2: not what was evaluated
    prod = _deploy(api, worker, "production", release_id=rel["id"])
    assert prod["status"] == "BLOCKED"
    assert _checks(prod)["behavior_tested"] == "FAIL" and _checks(prod)["promotion"] == "FAIL"
    detail = next(c["detail"] for c in prod["checks"] if c["check"] == "behavior_tested")
    assert "LLM_TEMPERATURE: evaluated 1, deploying 0.2" in detail
    assert "LLM_MODEL" not in detail

    _write_targets(deploy_env, _with_behavior(TARGETS_YAML))
    prod = _deploy(api, worker, "production", release_id=rel["id"])
    assert prod["status"] == "HEALTHY", prod
    assert _checks(prod)["behavior_tested"] == "PASS" and _checks(prod)["promotion"] == "PASS"


def test_evidence_that_cannot_show_its_behavior_does_not_approve_it(
    api, reviewer_api, worker, deploy_env, monkeypatch
):
    _, policy_vid, suite_id = _setup(api, monkeypatch)
    av = api.agent_version("customer-service", "5.0.0")
    # evaluated on development, whose target declares no behavior
    d = _deploy(api, worker, "development", agent_version_id=av["id"])
    assert d["behavior_digest"] is None and d["behavior"] == {}
    run = _run_on(api, worker, "5.0.0", suite_id, env="development")
    rel, dec = _release(api, "5.0.0", policy_vid, [run["id"]])
    assert "behavior_consistent" not in {r["rule"] for r in dec["rule_results"]}
    reviewer_api.post(f"/releases/{rel['id']}/reviews", {"verdict": "approve", "comment": "ok"})
    # staging declares behavior; the release cannot show what it evaluated
    _write_targets(deploy_env, _with_behavior(TARGETS_YAML))
    st = _deploy(reviewer_api, worker, "staging", release_id=rel["id"])
    assert _checks(st)["behavior_tested"] == "FAIL" and st["status"] == "BLOCKED"
    detail = next(c["detail"] for c in st["checks"] if c["check"] == "behavior_tested")
    assert "LLM_MODEL=m1, LLM_TEMPERATURE=1" in detail


def test_runs_that_cannot_show_their_behavior_hold_the_deployment_whatever_the_policy(
    api, reviewer_api, worker, deploy_env, monkeypatch
):
    """A release whose policy does not ask for provenance can mix runs with and without a
    fingerprint; the ones that show the deployed settings do not vouch for the others."""
    _setup(api, monkeypatch)
    lax = api.post(
        "/policies",
        {
            "yaml": POLICY.replace("id: test-release-policy", "id: lax-release-policy").replace(
                "require_artifact_provenance: true", "require_artifact_provenance: false"
            )
        },
    )["latest"]["id"]
    suite_id = api.by_slug("/test-suites", "cs-regression", "suite")["id"]
    av = api.agent_version("customer-service", "5.0.0")
    _deploy(api, worker, "development", agent_version_id=av["id"])
    undeclared = _run_on(api, worker, "5.0.0", suite_id, env="development")
    _write_targets(deploy_env, _with_behavior(TARGETS_YAML))
    _deploy(api, worker, "test", agent_version_id=av["id"])
    declared = _run_on(api, worker, "5.0.0", suite_id, env="test")
    rel, dec = _release(api, "5.0.0", lax, [declared["id"], undeclared["id"]])
    assert "behavior_consistent" not in {r["rule"] for r in dec["rule_results"]}
    reviewer_api.post(f"/releases/{rel['id']}/reviews", {"verdict": "approve", "comment": "ok"})

    st = _deploy(reviewer_api, worker, "staging", release_id=rel["id"])
    assert st["status"] == "BLOCKED", st
    assert _checks(st)["behavior_tested"] == "FAIL" and _checks(st)["promotion"] == "PASS"
    detail = next(c["detail"] for c in st["checks"] if c["check"] == "behavior_tested")
    assert "1 of the release's 2 evaluation runs do not show" in detail

    # evaluated again with every run on settings it can show: the deployment goes ahead
    rel2, _ = _release(api, "5.0.0", lax, [declared["id"]])
    reviewer_api.post(f"/releases/{rel2['id']}/reviews", {"verdict": "approve", "comment": "ok"})
    st = _deploy(reviewer_api, worker, "staging", release_id=rel2["id"])
    assert st["status"] == "HEALTHY", st
    assert _checks(st)["behavior_tested"] == "PASS"


SEED = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="  # a fixed test seed: 32 bytes 0..31


def _verify_cli(*args: str) -> tuple[int, str]:
    from agentrel_cli.main import app
    from typer.testing import CliRunner

    # whether it was withdrawn since is asked in test_release_withdrawal.py
    r = CliRunner().invoke(app, ["attestation", "verify", "--no-withdrawals", *args])
    return r.exit_code, r.output


def test_a_signed_release_decision_is_checked_where_the_platform_cannot_be_asked(
    api, reviewer_api, worker, deploy_env, monkeypatch
):
    """ADR-0025: every decision is signed when it is recorded; the operator of an on-premise
    target checks the manifest with nothing but the file and the public key."""
    import base64
    from functools import partial

    from agentrel_guardrails import attestation as att
    from agentrel_guardrails.receipts import public_key_b64

    verify = partial(att.verify, ignore_withdrawals=True)
    s = get_settings()
    monkeypatch.setattr(s, "attestation_key", SEED)
    monkeypatch.setattr(s, "attestation_key_id", "test-release-key")
    _, policy_vid, suite_id = _setup(api, monkeypatch)
    av = api.agent_version("customer-service", "5.0.0")
    _write_targets(
        deploy_env,
        _with_behavior(TARGETS_YAML).replace(
            "    registry: registry.example.test/agents\n",
            "    registry: registry.example.test/agents\n" + BEHAVIOR,
        ),
    )
    t = _deploy(api, worker, "test", agent_version_id=av["id"])
    run = _run_on(api, worker, "5.0.0", suite_id, env="test")
    rel, review = _release(api, "5.0.0", policy_vid, [run["id"]])
    keys_listed = api.get("/attestation-keys")
    assert [k["key_id"] for k in keys_listed] == ["test-release-key"] and not keys_listed[0]["retired"]
    key_arg = f"test-release-key={keys_listed[0]['public_key']}"
    keys = att.parse_keys(key_arg)

    # a decision awaiting review is signed too, and is not a release
    assert review["decision"] == "REVIEW" and review["attestation"]["key_id"] == "test-release-key"
    v = verify(api.get(f"/releases/{rel['id']}/attestation"), keys, artifact_digest=av["artifact_digest"])
    assert not v.ok and "the decision is REVIEW, not PASS" in v.problems[0]

    approved = reviewer_api.post(f"/releases/{rel['id']}/reviews", {"verdict": "approve", "comment": "ok"})
    assert approved["decision"] == "PASS"
    envelope = api.get(f"/releases/{rel['id']}/attestation")
    v = verify(envelope, keys, artifact_digest=av["artifact_digest"], behavior_digest=t["behavior_digest"])
    assert v.ok, v.problems
    p = v.predicate
    assert p["release"]["decisionId"] == str(approved["id"]) and p["agent"] == {
        "slug": "customer-service",
        "version": "5.0.0",
    }
    assert p["evidence"]["digest"] == approved["evidence_digest"] and p["reviews"] == {
        "approved": 1,
        "rejected": 0,
    }
    assert p["behavior"] == {
        "evaluated": {t["behavior_digest"]: {"LLM_MODEL": "m1", "LLM_TEMPERATURE": "1"}},
        "runsWithout": 0,
    }
    assert "@" not in json.dumps(p["reviews"])  # no reviewer names leave the platform
    # the platform and the standalone verifier compute the same fingerprint
    assert (
        att.behavior_digest(av["artifact_digest"], {"LLM_MODEL": "m1", "LLM_TEMPERATURE": "1"})
        == t["behavior_digest"]
    )
    # another image, another behavior, an untrusted key
    assert not verify(envelope, keys, artifact_digest="sha256:" + "d" * 64).ok
    assert not verify(envelope, keys, behavior_digest="sha256:" + "d" * 64).ok
    other = att.parse_keys("test-release-key=" + public_key_b64(att.private_key("A" * 43 + "=")))
    assert "does not verify" in verify(envelope, other).problems[0]

    # on-premise: the manifest carries the attestation and the behavior it must run with
    assert _deploy(reviewer_api, worker, "staging", release_id=rel["id"])["status"] == "HEALTHY"
    onprem = _deploy(api, worker, "acme-onprem", release_id=rel["id"])
    assert onprem["status"] == "DEPLOYED", onprem
    path = Path(onprem["details"]["deploy"]["manifest_path"])
    manifest = json.loads(path.read_text())
    assert manifest["attestation"] == envelope
    assert manifest["behavior"] == {"keys": ["LLM_MODEL", "LLM_TEMPERATURE"], "digest": t["behavior_digest"]}
    code, output = _verify_cli("--manifest", str(path), "--key", key_arg)
    assert code == 0, output
    assert "PASS" in output and "artifact, behavior match" in output

    # the operator changed a setting the release was evaluated with: refused
    edited = dict(manifest, env={**manifest["env"], "LLM_TEMPERATURE": "0.2"})
    path.write_text(json.dumps(edited))
    code, output = _verify_cli("--manifest", str(path), "--key", key_arg)
    assert code == 1 and "is not what its settings give" in output

    # the file alone proves who signed, not what may run: refused unless asked for as such
    decision = path.parent / "decision.intoto.json"
    decision.write_text(json.dumps(envelope))
    code, output = _verify_cli(str(decision), "--key", key_arg)
    assert code == 1 and "no artifact to compare" in output
    code, output = _verify_cli(str(decision), "--key", key_arg, "--artifact", av["artifact_digest"])
    assert code == 1 and "no behavior to compare" in output
    code, output = _verify_cli(str(decision), "--key", key_arg, "--signature-only")
    assert code == 0 and "this does not clear a deployment" in output
    code, output = _verify_cli(
        str(decision), "--key", key_arg, "--signature-only", "--artifact", av["artifact_digest"]
    )
    assert code != 0 and "compares nothing" in output
    # ... or the decision itself
    forged = json.loads(json.dumps(envelope))
    stmt = json.loads(base64.b64decode(forged["payload"]))
    stmt["predicate"]["decision"] = "PASS"
    stmt["subject"][0]["digest"] = {"sha256": "d" * 64}
    forged["payload"] = base64.b64encode(json.dumps(stmt).encode()).decode()
    path.write_text(json.dumps(dict(manifest, attestation=forged)))
    code, output = _verify_cli("--manifest", str(path), "--key", key_arg)
    assert code == 1 and "does not verify" in output


def test_without_a_key_decisions_are_not_signed(api, worker, deploy_env, monkeypatch):
    monkeypatch.setattr(get_settings(), "attestation_key", None)
    _, policy_vid, suite_id = _setup(api, monkeypatch)
    run = _run_on(api, worker, "5.0.0", suite_id)
    rel, dec = _release(api, "5.0.0", policy_vid, [run["id"]])
    assert dec["attestation"] is None
    with pytest.raises(ApiError) as exc:
        api.get(f"/releases/{rel['id']}/attestation")
    assert exc.value.status == 404 and "not signed" in str(exc.value)
    assert api.get("/attestation-keys") == []
