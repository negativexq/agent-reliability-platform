"""What ADR-0036 had left open: a milder judge, fewer repeats and a baseline somebody picked.

Each test starts with the way around: one person makes a release pass without touching a test or a policy."""

import json

import pytest
from agentrel_api.core.db import get_engine
from agentrel_cli.client import Api
from agentrel_cli.main import app
from sqlalchemy import text
from typer.testing import CliRunner

from tests.conftest import REVIEWER, api_for
from tests.integration.test_phase2_flows import JUDGE, SEMANTIC_SCENARIO, _judge_setup
from tests.integration.test_phase5_release import (  # noqa: F401 - deploy_env is a fixture
    _checks,
    _deploy,
    _release,
    _run_on,
    deploy_env,
)
from tests.integration.test_test_approval import (  # noqa: F401 - shop is a fixture
    POLICY,
    _ci,
    _decide,
    _refused,
    _scenario,
    _signed,
    _suite,
    shop,
)
from tests.support.fake_llm import judge_reply

pytestmark = pytest.mark.integration
PLAIN = """
id: plain
risk_level: high
quality: {task_success_rate: {min: 0.9}}
judges: {require_calibration: false}
evidence: {minimum_repeats: 1}
"""


def _judge(api, version_id, verdict="approve"):
    return api.post(f"/judge-versions/{version_id}/approval", {"verdict": verdict, "comment": "read it"})


def _check_of(dep, name):
    return next(c for c in dep["checks"] if c["check"] == name)


@pytest.fixture
def judged(api, reviewer_api, shop, fake_llm):  # noqa: F811
    """A suite whose only check is a judge that finds the answer poor: 2 of 5, and it passes from 4."""
    _, judge = _judge_setup(api)
    _scenario(api, SEMANTIC_SCENARIO.replace("  - type: hallucination\n    severity: medium\n", ""))
    suite = _suite(api, "judge-refund", name="judged")
    _decide(reviewer_api, suite["id"])
    fake_llm.responder = lambda body: judge_reply(2)
    return suite, judge["version"]


def test_a_pipeline_that_makes_the_judge_milder_does_not_reach_production(
    client, api, reviewer_api, worker, judged
):
    suite, first = judged
    ci = _ci(client, api)
    policy = api.post("/policies", {"yaml": PLAIN})
    policy = policy["latest"]["id"]
    _judge(reviewer_api, first["id"])
    _, dec = _release(ci, "5.1.1", policy, [_run_on(ci, worker, "5.1.1", suite["id"])["id"]])
    assert dec["decision"] == "BLOCK", dec["reason"]

    # no test and no policy is touched: 2 of 5 is a pass from now on
    mild = ci.post("/judges", {**JUDGE, "pass_threshold": 2})["version"]
    rel, dec = _release(ci, "5.1.1", policy, [_run_on(ci, worker, "5.1.1", suite["id"])["id"]])
    assert dec["decision"] == "PASS", dec["reason"]
    dep = _deploy(api, worker, "production", release_id=rel["id"])
    assert dep["status"] == "BLOCKED"
    check = _check_of(dep, "tests_approved")
    assert "judge qa-judge v2" in check["detail"]
    assert [(t["kind"], t["version_id"]) for t in check["data"]["tests"]] == [("judge", mild["id"])]
    assert _signed(api, rel)["tests"] == {"runs": 1, "approved": 1, "judges": 1, "judgesApproved": 0}

    # the reviewer sees the threshold, and may still say yes
    state = reviewer_api.get(f"/judge-versions/{mild['id']}/approval")
    (change,) = state["changes"]["changed"]
    assert (change["before"]["pass_threshold"], change["after"]["pass_threshold"]) == (4, 2)
    assert state["base"]["version"] == 1
    _judge(reviewer_api, mild["id"])
    dep = _deploy(api, worker, "production", release_id=rel["id"])
    assert dep["status"] == "HEALTHY", dep["checks"]
    api.post(f"/releases/{rel['id']}/evaluate")
    payload = _signed(api, rel)
    assert payload["tests"]["judgesApproved"] == 1
    assert "reviewer@" not in json.dumps(payload["tests"])

    _judge(reviewer_api, mild["id"], "withdraw")
    assert _deploy(api, worker, "production", release_id=rel["id"])["status"] == "BLOCKED"


def test_who_may_approve_a_judge(client, api, reviewer_api, fake_llm):
    _, judge = _judge_setup(api)
    v1 = judge["version"]
    _refused(403, _judge, api, v1["id"])  # wrote it
    _refused(403, _judge, _ci(client, reviewer_api), v1["id"])
    done = _judge(reviewer_api, v1["id"])
    assert done["approval"]["comment"] == "read it"
    assert "already" in _refused(409, _judge, reviewer_api, v1["id"])

    # the reviewer writes one, the admin fixes a word in it: both wrote what is new
    v2 = reviewer_api.post("/judges", {**JUDGE, "pass_threshold": 2})["version"]
    v3 = api.post("/judges", {**JUDGE, "pass_threshold": 2, "guidelines": "Be brief."})["version"]
    assert _judge(api, v2["id"])["approval"]
    _judge(api, v2["id"], "withdraw")
    for who in (api, reviewer_api):
        _refused(403, _judge, who, v3["id"])
    shown = api.get(f"/judges/{judge['judge_id']}")["versions"]
    assert [bool(v["approval"]) for v in shown] == [False, False, True]
    actions = [e["action"] for e in api.get("/audit-events?resource_type=judge_version")["items"]]
    assert {"judge_version.approve", "judge_version.withdraw"} <= set(actions)
    _refused(404, _judge, reviewer_api, "00000000-0000-0000-0000-000000000000")
    with get_engine().connect() as c, pytest.raises(Exception, match="immutable|never"), c.begin():
        c.execute(text("DELETE FROM test_approvals WHERE judge_version_id IS NOT NULL"))


def test_a_run_that_repeats_less_than_the_test_says_is_not_what_was_read(api, reviewer_api, worker, shop):  # noqa: F811
    often = """
id: often
name: Asked three times
agent: customer-service
fixture: {customer: {id: C-1001}}
steps: [{user: "refund please"}]
assertions: [{type: output_not_contains, text: zzz}]
execution: {repeat: 3}
"""
    _scenario(api, often)
    suite = _suite(api, "often", name="repeated")
    _decide(reviewer_api, suite["id"])
    policy = api.post("/policies", {"yaml": PLAIN})
    policy = policy["latest"]["id"]
    rel, dec = _release(api, "5.1.1", policy, [_run_on(api, worker, "5.1.1", suite["id"])["id"]])  # once
    assert dec["decision"] == "PASS", dec["reason"]
    dep = _deploy(api, worker, "production", release_id=rel["id"])
    assert dep["status"] == "BLOCKED"
    assert "1 of its scenarios fewer times" in _check_of(dep, "tests_approved")["detail"]
    assert _signed(api, rel)["tests"] == {"runs": 1, "approved": 0}

    av = api.agent_version("customer-service", "5.1.1")["id"]
    for more in ({}, {"repeat": 4}):  # as it says, and more often
        run = api.post("/evaluation-runs", {"agent_version_id": av, "suite_id": suite["id"], **more})
        worker.drain()
        rel, _ = _release(api, "5.1.1", policy, [run["id"]])
        assert _deploy(api, worker, "production", release_id=rel["id"])["status"] == "HEALTHY"


def test_the_baseline_is_a_version_that_served(client, api, reviewer_api, worker, shop):  # noqa: F811
    """Against a bad version nobody shipped, no version is a step back."""
    _decide(reviewer_api, shop["id"])
    policy = api.post("/policies", {"yaml": POLICY + "regression: {max_task_success_drop: 0.0}\n"})
    policy = policy["latest"]["id"]
    runs = {v: _run_on(api, worker, v, shop["id"])["id"] for v in ("5.0.0", "5.1.0", "5.1.1")}

    def ship(version, baseline=None):
        av = api.agent_version("customer-service", version)["id"]
        body = {"agent_version_id": av, "policy_version_id": policy, "evaluation_run_ids": [runs[version]]}
        rel = api.post("/releases", {**body, "baseline_run_id": baseline and runs[baseline]})
        dec = api.post(f"/releases/{rel['id']}/evaluate")
        assert dec["decision"] == "PASS", dec["reason"]
        return rel, _deploy(api, worker, "production", release_id=rel["id"])

    # nothing served yet, so there is nothing better to compare with
    _, dep = ship("5.0.0", "5.1.0")
    assert dep["status"] == "HEALTHY" and _checks(dep)["baseline_served"] == "PASS"
    _, dep = ship("5.1.1", "5.1.0")
    assert dep["status"] == "BLOCKED" and _checks(dep)["baseline_served"] == "FAIL"
    assert "5.1.0, which was not serving" in _check_of(dep, "baseline_served")["detail"]
    assert "on 5.0.0 and" in _check_of(dep, "baseline_served")["detail"]
    rel, dep = ship("5.1.1", "5.0.0")
    assert dep["status"] == "HEALTHY" and _checks(dep)["baseline_served"] == "PASS"
    # 5.0.0 served when it was decided: that another version serves since does not take it back
    assert _checks(_deploy(api, worker, "production", release_id=rel["id"]))["baseline_served"] == "PASS"
    # without a baseline the policy says itself whether one is needed
    assert "baseline_served" not in _checks(ship("5.1.1")[1])
    second = api_for(client, REVIEWER)
    api.request("PATCH", "/environments/production", json={"require_approved_tests": False})
    assert "baseline_served" not in _checks(ship("5.1.1", "5.1.0")[1]) and second


def test_the_cli_approves_a_judge(client, api, monkeypatch, fake_llm):
    _judge_setup(api)
    monkeypatch.setattr(Api, "connect", classmethod(lambda cls, url, key: cls(client, key)))

    cmd = ["test", "approve", "qa-judge", "--judge"]

    def cli(*args):
        return CliRunner().invoke(app, ["--api-key", REVIEWER, *cmd, *args])

    assert "qa-judge: v1, not approved" in cli("--show").output
    assert "qa-judge: approved" in cli("--comment", "read").output
    api.post("/judges", {**JUDGE, "pass_threshold": 3})
    shown = cli("--show").output
    assert "qa-judge: v2, not approved" in shown and "changed  qa-judge" in shown
