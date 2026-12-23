"""ADR-0037: taking back what was decided about an artifact, inside the platform and for whoever already
holds a signed PASS."""

import base64
import json

import pytest
from agentrel_api.core.config import get_settings
from agentrel_cli.client import Api, ApiError
from agentrel_cli.main import app
from typer.testing import CliRunner

from tests.conftest import REVIEWER, api_for
from tests.integration.test_phase5_release import (  # noqa: F401 - deploy_env is a fixture
    _checks,
    _deploy,
    _release,
    _run_on,
    deploy_env,
)
from tests.integration.test_test_approval import POLICY, _refused, _signed, shop  # noqa: F401 - fixture

pytestmark = pytest.mark.integration
WHY = "it sends card numbers to the log"


@pytest.fixture
def live(api, worker, shop):  # noqa: F811
    return go_live(api, worker, shop)


def go_live(api, worker, shop):  # noqa: F811
    """5.1.1 passed and serves production; its signed decision is outside."""
    api.request("PATCH", "/environments/production", json={"require_approved_tests": False})
    policy = api.post("/policies", {"yaml": POLICY})["latest"]["id"]
    run = _run_on(api, worker, "5.1.1", shop["id"])["id"]
    rel, dec = _release(api, "5.1.1", policy, [run])
    assert dec["decision"] == "PASS", dec["reason"]
    dep = _deploy(api, worker, "production", release_id=rel["id"])
    assert dep["status"] == "HEALTHY", dep["checks"]
    envelope = api.get(f"/releases/{rel['id']}/attestation")
    return {"release": rel, "policy": policy, "run": run, "deployment": dep, "envelope": envelope}


def _withdraw(api, rel, reason=WHY):
    return api.post(f"/releases/{rel['id']}/withdraw", {"reason": reason})


def _verify(tmp_path, api, envelope, *args, withdrawals=None):
    keys = api.get("/attestation-keys")[0]
    decision, listed = tmp_path / "d.json", tmp_path / "w.json"
    decision.write_text(json.dumps(envelope))
    listed.write_text(json.dumps(withdrawals or api.get("/attestation-withdrawals")))
    digest = json.loads(base64.b64decode(envelope["payload"]))["subject"][0]["digest"]["sha256"]
    key = f"{keys['key_id']}={keys['public_key']}"
    more = ["--artifact", f"sha256:{digest}", *(args or ("--withdrawals", str(listed)))]
    r = CliRunner().invoke(app, ["attestation", "verify", str(decision), "--key", key, *more])
    return r.exit_code, r.output


def test_a_signed_pass_that_was_withdrawn_does_not_verify(api, reviewer_api, live, tmp_path):
    before = api.get("/attestation-withdrawals")
    code, output = _verify(tmp_path, api, live["envelope"])
    assert code == 0 and "not withdrawn" in output, output
    # leaving the question out is a failure, and saying so is not
    code, output = _verify(tmp_path, api, live["envelope"], "--no-withdrawals")
    assert code == 0 and "not asked whether it was withdrawn" in output
    code, output = _verify(tmp_path, api, live["envelope"], "--max-age-days", "3")
    assert code == 1 and "no list of withdrawals" in output

    out = _withdraw(reviewer_api, live["release"])
    assert out["decision"]["decision"] == "BLOCK" and WHY not in out["decision"]["reason"]
    assert out["withdrawal"]["reason"] == WHY and out["withdrawal"]["signed_off"] is False
    assert [s["environment"] for s in out["withdrawal"]["serving"]] == ["production"]
    assert _signed(api, out)["withdrawal"]["id"] == out["withdrawal"]["id"]  # its BLOCK says which
    code, output = _verify(tmp_path, api, live["envelope"])
    assert code == 1 and "withdrawn on" in output
    # neither the reason nor who it was leaves the platform
    for doc in (api.get("/attestation-withdrawals"), api.get(f"/releases/{out['id']}/attestation")):
        text = base64.b64decode(doc["payload"]).decode()
        assert "card numbers" not in text and "@" not in text
    # the list from before cannot know, and is still accepted for a while: that is its age limit
    assert _verify(tmp_path, api, live["envelope"], withdrawals=before)[0] == 0
    event = api.get("/audit-events", params={"resource_type": "release"})["items"][0]
    assert event["action"] == "release.withdraw" and event["data"]["reason"] == WHY


def test_withdrawing_is_about_the_artifact(client, api, reviewer_api, worker, live):
    """A second release of the same image, from the same runs, would otherwise pass at once."""
    rel, policy, run = live["release"], live["policy"], live["run"]
    twin, dec = _release(api, "5.1.1", policy, [run])
    assert dec["decision"] == "PASS"
    _withdraw(reviewer_api, rel)
    assert api.get(f"/releases/{twin['id']}")["decision"]["decision"] == "BLOCK"
    assert _deploy(api, worker, "production", release_id=twin["id"])["status"] == "BLOCKED"

    # the pipeline tries again: the same release, a new one, and a new run
    ci = api_for(client, api.post("/api-keys", {"name": "pipeline", "use": "ci"})["key"])
    assert ci.post(f"/releases/{rel['id']}/evaluate")["decision"] == "REVIEW"
    again = _run_on(api, worker, "5.1.1", api.by_slug("/test-suites", "cs-regression", "suite")["id"])["id"]
    third, dec = _release(ci, "5.1.1", policy, [again])
    assert dec["decision"] == "REVIEW" and "this artifact was withdrawn on" in dec["reason"]
    assert _signed(api, third)["withdrawal"]["id"] == api.get(f"/releases/{rel['id']}")["withdrawal"]["id"]
    assert _deploy(api, worker, "production", release_id=third["id"])["status"] != "HEALTHY"
    # another version is not concerned
    fine = _run_on(api, worker, "5.0.0", api.by_slug("/test-suites", "cs-regression", "suite")["id"])["id"]
    assert _release(ci, "5.0.0", policy, [fine])[1]["decision"] == "PASS"


def test_a_person_can_let_it_through_again(api, reviewer_api, worker, live, tmp_path):
    rel = live["release"]
    _withdraw(reviewer_api, rel)
    _refused(409, _withdraw, reviewer_api, rel)  # already withdrawn
    api.post(f"/releases/{rel['id']}/evaluate")
    _refused(403, api.post, f"/releases/{rel['id']}/reviews", {"verdict": "approve"})  # its creator
    ok = reviewer_api.post(f"/releases/{rel['id']}/reviews", {"verdict": "approve", "comment": "log fixed"})
    assert ok["decision"] == "PASS"
    page = api.get(f"/releases/{rel['id']}")
    assert page["withdrawal"]["signed_off"] is True
    assert _deploy(api, worker, "production", release_id=rel["id"])["status"] == "HEALTHY"
    new = api.get(f"/releases/{rel['id']}/attestation")
    assert _verify(tmp_path, api, new)[0] == 0
    assert _verify(tmp_path, api, live["envelope"])[0] == 1  # the first one stays withdrawn

    # and withdrawn again: the sign-off was for the withdrawal it knew
    _withdraw(reviewer_api, rel, "the fix was not in the image")
    assert _verify(tmp_path, api, new)[0] == 1
    assert api.post(f"/releases/{rel['id']}/evaluate")["decision"] == "REVIEW"


def test_who_may_withdraw(client, api, reviewer_api, live):
    rel = live["release"]
    for use in ("ci", "mcp:write"):
        key = reviewer_api.post("/api-keys", {"name": use, "use": use})["key"]
        _refused(403, _withdraw, api_for(client, key), rel)
    _refused(422, _withdraw, reviewer_api, rel, "")
    fresh = api.post(
        "/releases",
        {
            "agent_version_id": api.agent_version("customer-service", "5.1.0")["id"],
            "policy_version_id": live["policy"],
            "evaluation_run_ids": [live["run"]],
        },
    )
    assert "nothing was decided" in _refused(409, _withdraw, reviewer_api, fresh)
    # the creator of a release cannot approve it, but can say that it is bad
    assert _withdraw(api, rel)["decision"]["decision"] == "BLOCK"


def test_a_rollback_does_not_bring_it_back(api, reviewer_api, worker, live, shop):  # noqa: F811
    """5.1.1 (withdrawn) and 5.0.0 served before what serves now: the rollback skips the withdrawn one."""
    run = _run_on(api, worker, "5.0.0", shop["id"])["id"]
    old, _ = _release(api, "5.0.0", live["policy"], [run])
    assert _deploy(api, worker, "production", release_id=old["id"])["status"] == "HEALTHY"
    assert _deploy(api, worker, "production", release_id=live["release"]["id"])["status"] == "HEALTHY"
    now = _deploy(api, worker, "production", release_id=old["id"])
    withdrawn = _withdraw(reviewer_api, live["release"])
    assert withdrawn["withdrawal"]["serving"] == []
    last = next(
        d
        for d in api.get("/deployments", params={"environment": "production"})
        if d["release"]["id"] == live["release"]["id"] and d["status"] == "SUPERSEDED"
    )
    path = f"/deployments/{now['id']}/rollback"
    refused = _refused(409, api.post, path, {"reason": "errors", "to_deployment_id": last["id"]})
    assert "withdrawn" in refused
    # let through again by a reviewer, it can be rolled back to like any other
    api.post(f"/releases/{live['release']['id']}/evaluate")
    assert "no earlier healthy" in _refused(409, api.post, path, {"reason": "errors"})  # not yet
    reviewer_api.post(f"/releases/{live['release']['id']}/reviews", {"verdict": "approve"})
    back = api.post(path, {"reason": "errors"})
    assert back["agent_version"]["version"] == "5.1.1" and back["status"] == "APPROVED"


def test_only_a_decision_that_knows_the_withdrawal_signs_it_off():
    from uuid import uuid4

    from agentrel_api.core.db import utcnow
    from agentrel_api.modules.releases.models import ArtifactWithdrawal, ReleaseDecision
    from agentrel_api.modules.releases.withdrawals import withdrawal_out

    w = ArtifactWithdrawal(id=uuid4(), actor="a", reason="r", created_at=utcnow())
    for known, decision, signed_off in (
        (w.id, "PASS", True),
        (w.id, "REVIEW", False),
        (uuid4(), "PASS", False),
    ):
        d = ReleaseDecision(decision=decision, evidence={"withdrawal": {"id": str(known)}})
        assert withdrawal_out(w, d)["signed_off"] is signed_off
    old = ReleaseDecision(decision="PASS", evidence={})  # from before there were withdrawals
    assert withdrawal_out(w, old)["signed_off"] is False and withdrawal_out(w, None)["signed_off"] is False


def test_without_a_key_there_is_no_list(api, reviewer_api, live, monkeypatch):
    monkeypatch.setattr(get_settings(), "attestation_key", None)
    assert "no attestation key" in _refused(404, api.get, "/attestation-withdrawals")
    out = _withdraw(reviewer_api, live["release"])  # inside the platform it works all the same
    assert out["decision"]["decision"] == "BLOCK" and out["decision"]["attestation"] is None


def test_the_cli(client, api, live, monkeypatch, tmp_path):
    monkeypatch.setattr(Api, "connect", classmethod(lambda cls, url, key: cls(client, key)))

    def cli(*args):
        return CliRunner().invoke(app, ["--api-key", REVIEWER, *args])

    done = cli("release", "withdraw", "--release", live["release"]["id"], "--reason", WHY)
    assert done.exit_code == 0 and "still serving in production" in done.output, done.output
    path = tmp_path / "list.json"
    assert cli("attestation", "withdrawals", "-o", str(path)).exit_code == 0
    doc = json.loads(base64.b64decode(json.loads(path.read_text())["payload"]))
    assert [w["artifact"] for w in doc["withdrawn"]] == [live["release"]["artifact_digest"]]
    with pytest.raises(ApiError):
        api.post(f"/releases/{live['release']['id']}/withdraw", {"reason": WHY})


def test_a_decision_is_made_before_a_withdrawal_or_knows_it(api, reviewer_api, live):
    """Whoever decides about an artifact waits for a withdrawal under way, and the other way round."""
    from threading import Thread

    from agentrel_api.core.db import session_scope
    from agentrel_api.modules.releases.models import Release
    from agentrel_api.modules.releases.withdrawals import lock_artifact

    rel = live["release"]
    calls = (
        lambda: api.post(f"/releases/{rel['id']}/evaluate"),
        lambda: _withdraw(reviewer_api, rel),
    )
    for call in calls:
        thread = Thread(target=call)
        with session_scope() as db:
            row = db.get(Release, rel["id"])
            lock_artifact(db, row.workspace_id, row.artifact_digest)
            thread.start()
            thread.join(1)
            assert thread.is_alive()
        thread.join(10)
        assert not thread.is_alive()
