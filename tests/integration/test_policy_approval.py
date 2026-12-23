"""ADR-0035: an environment accepts only a policy that a reviewer has read.

The first test is what the 2026-12-22 review did: a pipeline's key loosens the policy, a release that
needed a person passes without one, and the decision is signed."""

import base64
import json
from pathlib import Path

import pytest
from agentrel_api.core.config import get_settings
from agentrel_api.core.db import get_engine
from agentrel_cli import demo
from agentrel_cli.client import Api, ApiError
from agentrel_cli.main import app
from sqlalchemy import text
from typer.testing import CliRunner

from tests.conftest import REVIEWER, api_for
from tests.integration.test_phase5_release import (  # noqa: F401 - deploy_env is a fixture
    ENVS,
    _checks,
    _deploy,
    _fake_inspect,
    _release,
    _run_on,
    deploy_env,
)
from tests.support.demo import AGENT_URL, BACKEND_URL

pytestmark = pytest.mark.integration

STRICT = """
id: shipping
risk_level: high
critical_constraints:
  approval_bypasses: {max: 0, control: approval_bypass}
quality:
  task_success_rate: {min: 0.9}
release:
  require_human_review: true
"""
LOOSE = "id: shipping\nrisk_level: high\nevidence: {minimum_repeats: 1}\n"


@pytest.fixture
def shop(api, worker, deploy_env, monkeypatch):  # noqa: F811
    """The demo agent with one evaluated version, and a production environment without a predecessor."""
    monkeypatch.setattr(get_settings(), "attestation_key", base64.b64encode(b"k" * 32).decode())
    production = {k: v for k, v in ENVS[3].items() if k != "promote_from"}
    monkeypatch.setattr(demo, "inspect_image", _fake_inspect)
    monkeypatch.setattr(demo, "DEMO_ENVIRONMENTS", [ENVS[1], production])
    demo.setup(api, Path(__file__).resolve().parents[2], AGENT_URL, BACKEND_URL, log=lambda *_: None)
    demo.setup_release(api, Path("."), AGENT_URL, BACKEND_URL, log=lambda *_: None)
    # its tests are the subject of ADR-0036 (test_test_approval.py)
    api.request("PATCH", "/environments/production", json={"require_approved_tests": False})
    suite = api.by_slug("/test-suites", "cs-regression", "suite")
    return _run_on(api, worker, "5.1.1", suite["id"])["id"]


def _policy(api, yaml):
    return api.post("/policies", {"yaml": yaml})["latest"]


def _approval(api, version_id, verdict="approve", comment="read it"):
    return api.post(f"/policy-versions/{version_id}/approval", {"verdict": verdict, "comment": comment})


def _refused(status, call, *a, **kw):
    with pytest.raises(ApiError) as exc:
        call(*a, **kw)
    assert exc.value.status == status, exc.value
    return str(exc.value)


def test_a_pipeline_that_loosens_the_policy_does_not_reach_production(client, api, worker, shop):
    ci = api_for(client, api.post("/api-keys", {"name": "pipeline", "use": "ci"})["key"])
    _, held = _release(ci, "5.1.1", _policy(ci, STRICT)["id"], [shop])
    assert held["decision"] == "REVIEW", held["reason"]

    rel, passed = _release(ci, "5.1.1", _policy(ci, LOOSE)["id"], [shop])
    assert passed["decision"] == "PASS" and passed["attestation"]  # signed, and nobody took part

    dep = _deploy(api, worker, "production", release_id=rel["id"])
    assert dep["status"] == "BLOCKED"
    assert _checks(dep)["policy_approved"] == "FAIL"

    # a person who did not write it reads it: the same release may go out now
    reviewer = api_for(client, REVIEWER)
    _approval(reviewer, rel["policy"]["version_id"])
    dep = _deploy(api, worker, "production", release_id=rel["id"])
    assert dep["status"] == "HEALTHY" and _checks(dep)["policy_approved"] == "PASS"


def test_who_may_approve_a_policy_version(client, api, reviewer_api):
    mine = _policy(api, STRICT)
    assert mine["approval"] is None
    # not its author, not a key for one use, not an engineer
    assert "author" in _refused(403, _approval, api, mine["id"])
    theirs = _policy(reviewer_api, STRICT.replace("shipping", "second"))
    for use in ("ci", "mcp:read", "mcp:write"):
        key = reviewer_api.post("/api-keys", {"name": use, "use": use})["key"]
        _refused(403, _approval, api_for(client, key), mine["id"])
    _refused(403, _approval, reviewer_api, theirs["id"])
    # a version written with the member's CI key is the member's own
    ci = api_for(client, api.post("/api-keys", {"name": "pipeline", "use": "ci"})["key"])
    by_ci = _policy(ci, LOOSE)
    _refused(403, _approval, api, by_ci["id"])

    done = _approval(reviewer_api, mine["id"])
    assert done["approval"]["comment"] == "read it" and done["approval"]["reviewer"]
    assert "already" in _refused(409, _approval, reviewer_api, mine["id"])
    _refused(422, _approval, reviewer_api, mine["id"], verdict="maybe")
    events = api.get("/audit-events", params={"resource_type": "policy"})["items"]
    assert events[0]["action"] == "policy_version.approve"
    assert events[0]["data"]["digest"] == mine["digest"]


def test_an_approval_is_for_one_version_and_can_be_withdrawn(api, reviewer_api, worker, shop):
    v1 = _policy(api, STRICT)
    _approval(reviewer_api, v1["id"])
    v2 = _policy(api, LOOSE)
    page = api.get(f"/policies/{api.by_slug('/policies', 'shipping', 'policy')['id']}")
    assert [bool(v["approval"]) for v in page["versions"]] == [False, True]  # newest first
    assert page["latest"]["approval"] is None

    rel, _ = _release(api, "5.1.1", v2["id"], [shop])
    _approval(reviewer_api, v2["id"])
    assert _deploy(api, worker, "production", release_id=rel["id"])["status"] == "HEALTHY"
    _approval(reviewer_api, v2["id"], verdict="withdraw", comment="too loose")
    _refused(409, _approval, reviewer_api, v2["id"], verdict="withdraw")
    dep = _deploy(api, worker, "production", release_id=rel["id"])
    assert dep["status"] == "BLOCKED"
    check = next(c for c in dep["checks"] if c["check"] == "policy_approved")
    assert "shipping v2" in check["detail"]  # says which policy, and what to do


def test_the_evidence_says_who_approved_the_policy(api, reviewer_api, shop):
    v = _policy(api, LOOSE)
    rel, first = _release(api, "5.1.1", v["id"], [shop])
    before = api.get(f"/releases/{rel['id']}/evidence")["evidence"]
    assert before["policy"]["approval"] is None
    _approval(reviewer_api, v["id"])
    api.post(f"/releases/{rel['id']}/evaluate")
    after = api.get(f"/releases/{rel['id']}/evidence")["evidence"]
    assert after["policy"]["approval"]["reviewer"] and after["policy"]["approval"]["at"]
    # approving the policy does not make a person review the release again
    assert after["fingerprint"] == before["fingerprint"]
    envelope = api.get(f"/releases/{rel['id']}/attestation")
    payload = json.loads(base64.b64decode(envelope["payload"]))["predicate"]
    assert payload["policy"]["approvedAt"] == after["policy"]["approval"]["at"]
    assert after["policy"]["approval"]["reviewer"] not in json.dumps(payload)  # named in the platform only


def test_a_rollback_is_not_held_up(api, reviewer_api, worker, shop):
    suite = api.by_slug("/test-suites", "cs-regression", "suite")
    old_run = _run_on(api, worker, "5.0.0", suite["id"])["id"]
    v = _policy(api, LOOSE)
    _approval(reviewer_api, v["id"])
    for version, run in (("5.0.0", old_run), ("5.1.1", shop)):
        rel, _ = _release(api, version, v["id"], [run])
        dep = _deploy(api, worker, "production", release_id=rel["id"])
        assert dep["status"] == "HEALTHY", dep
    _approval(reviewer_api, v["id"], verdict="withdraw")
    back = api.post(f"/deployments/{dep['id']}/rollback", {"reason": "errors"})
    check = next(c for c in back["checks"] if c["check"] == "policy_approved")
    assert back["status"] == "APPROVED" and check["status"] == "WARN"
    assert "not enforced for a rollback" in check["detail"]


def test_the_environment_says_whether_it_asks(client, api, reviewer_api, deploy_env):  # noqa: F811
    def create(kind, **kw):
        slug = f"{kind}-{len(kw)}"
        gate = "none" if kind in ("development", "test") else "release"
        return api.post("/environments", {"slug": slug, "kind": kind, "target": "t-dev", "gate": gate, **kw})

    kinds = ("development", "test", "staging", "production", "onprem")
    asked = {k: create(k)["require_approved_policy"] for k in kinds}
    assert asked == {
        "development": False,
        "test": False,
        "staging": False,
        "production": True,
        "onprem": True,
    }
    assert create("staging", require_approved_policy=True)["require_approved_policy"] is True
    assert create("production", require_approved_policy=False)["require_approved_policy"] is False
    # no gate, no release, so no policy to ask about
    with pytest.raises(ApiError) as exc:
        create("test", require_approved_policy=True)
    assert exc.value.status == 422

    path, off = "/environments/production-0", {"require_approved_policy": False}
    _refused(403, reviewer_api.request, "PATCH", path, json=off)
    assert api.request("PATCH", path, json=off)["require_approved_policy"] is False
    assert api.get(path)["require_approved_policy"] is False
    api.request("PATCH", path, json=off)  # nothing changes, nothing is recorded
    _refused(422, api.request, "PATCH", path, json={**off, "gate": "none"})  # only this can change
    _refused(422, api.request, "PATCH", "/environments/test-0", json={"require_approved_policy": True})
    changes = [
        e
        for e in api.get("/audit-events", params={"limit": 200})["items"]
        if e["action"] == "environment.update"
    ]
    assert len(changes) == 1
    assert changes[0]["data"]["before"] == {"require_approved_policy": True}


def test_an_approval_is_never_changed_and_names_the_text_it_was_for(api, reviewer_api, worker, shop):
    v = _policy(api, LOOSE)
    _approval(reviewer_api, v["id"])
    with get_engine().connect() as c:
        for stmt in ("UPDATE policy_approvals SET verdict='withdraw'", "DELETE FROM policy_approvals"):
            with pytest.raises(Exception, match="immutable|never"), c.begin():
                c.execute(text(stmt))
    # an approval of another text than the one the decision was made under is none
    rel, _ = _release(api, "5.1.1", v["id"], [shop])
    with get_engine().begin() as c:
        c.execute(text("ALTER TABLE policy_approvals DISABLE TRIGGER policy_approvals_immutable"))
        c.execute(text("UPDATE policy_approvals SET digest='sha256:other'"))
        c.execute(text("ALTER TABLE policy_approvals ENABLE TRIGGER policy_approvals_immutable"))
    dep = _deploy(api, worker, "production", release_id=rel["id"])
    assert dep["status"] == "BLOCKED" and _checks(dep)["policy_approved"] == "FAIL"


def test_the_cli_approves_what_a_pipeline_applied(client, api, monkeypatch, tmp_path):
    monkeypatch.setattr(Api, "connect", classmethod(lambda cls, url, key: cls(client, key)))

    def cli(key, *args):
        return CliRunner().invoke(app, ["--api-key", key, *args])

    file = tmp_path / "policy.yaml"
    file.write_text(STRICT)
    ci = api.post("/api-keys", {"name": "pipeline", "use": "ci"})["key"]
    assert (
        "shipping v1 (new version), not approved by a reviewer"
        in cli(ci, "policy", "apply", str(file)).output
    )
    assert cli(ci, "policy", "approve", "shipping").exit_code == 2
    done = cli(REVIEWER, "policy", "approve", "shipping", "--comment", "read")
    assert done.exit_code == 0 and "shipping v1: approved" in done.output
    assert "not approved" not in cli(ci, "policy", "apply", str(file)).output
    assert cli(REVIEWER, "policy", "approve", "shipping", "--version", "7").exit_code == 2
    assert "withdrawn" in cli(REVIEWER, "policy", "approve", "shipping", "--withdraw").output
    assert api.by_slug("/policies", "shipping", "policy")["latest"]["approval"] is None
