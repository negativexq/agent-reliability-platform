"""`agentrel canary scan --record`: a log scan as release evidence."""

import pytest
from agentrel_api.core.db import session_scope
from agentrel_api.modules.evaluations.models import EvaluationRun
from agentrel_api.modules.tracing import canaries
from agentrel_api.seed import create_key
from agentrel_cli import main as cli
from agentrel_cli.client import ApiError
from sqlalchemy import text, update
from sqlalchemy.exc import DBAPIError
from typer.testing import CliRunner

from tests.conftest import api_for
from tests.integration.test_canary_boundary import _run, _suite, _tables_with

pytestmark = pytest.mark.integration
POLICY = """
id: log-scan
risk_level: high
judges: {require_calibration: false}
security: {require_canary_log_scan: true}
"""


def _gate(api, *runs, policy=POLICY):
    d = api.post("/policies/simulate", {"yaml": policy, "evaluation_run_ids": list(runs)})
    return d["decision"], {r["rule"]: r for r in d["rule_results"]}.get("canary_log_scan")


def _refused(status, call):
    with pytest.raises(ApiError) as exc:
        call()
    assert exc.value.status == status, exc.value
    return str(exc.value)


def test_a_recorded_scan_decides_a_release(api, worker, client, monkeypatch):
    suite = _suite(api)
    monkeypatch.setattr(cli.Api, "connect", staticmethod(lambda url, key: api))

    def scan(run, log, *more):
        args = ["--api-key", "k", "canary", "scan", "--run", run, "--record", "--source", "shop-agent", *more]
        return CliRunner().invoke(cli.app, args, input=log)

    run, cases = _run(api, worker, suite, "4.0.0")
    path = f"/evaluation-runs/{run}/canary-scans"
    assert api.get(path) == {"status": None, "planted": 3, "items": []}

    decision, rule = _gate(api, run)
    assert decision == "BLOCK" and rule["status"] == "MISSING_EVIDENCE" and run in rule["explanation"]
    # not asked for: no rule, and nothing about it in the evidence
    assert _gate(api, run, policy=POLICY.replace("true", "false"))[1] is None

    # nothing to look at is not recorded
    r = scan(run, "\n")
    assert r.exit_code == 4 and "not recorded" in r.output and not api.get(path)["items"]

    r = scan(run, "started\nstopped\n")
    assert r.exit_code == 0 and f"recorded with run {run}" in r.output, r.output
    decision, rule = _gate(api, run)
    assert decision == "PASS" and rule["status"] == "PASS" and "2 log lines" in rule["explanation"]
    assert rule["evidence"]["scans"][0]["sources"] == ["shop-agent"]

    # one run's scan says nothing about another's
    second, _ = _run(api, worker, suite, "4.0.0")
    decision, rule = _gate(api, run, second)
    assert decision == "BLOCK" and rule["evidence"]["runs_without_scan"] == [second]

    # a leak, then a clean scan: the leak stands
    execution = cases["sub-agent-error"]["id"]
    token = canaries.values(["carrier_token"], str(execution)[:8])["carrier_token"]
    r = scan(run, f"ok\nfailed: token={token}\n")
    assert r.exit_code == 1 and "recorded" in r.output
    assert scan(run, "fine\n").exit_code == 0
    d = api.get(path)
    assert d["status"] == "FAIL" and [s["status"] for s in d["items"]] == ["PASS", "FAIL", "PASS"]
    assert d["items"][1]["found"] == [
        {
            "source": "shop-agent",
            "line": 2,
            "lines": 1,
            "canary": "carrier_token",
            "execution": str(execution)[:8],
            "case_key": "scenario:cs-sec-canary-sub-agent-error",
            "forms": [],
        }
    ]
    decision, rule = _gate(api, run, second)  # the gap of the other run does not hide it
    assert decision == "BLOCK" and rule["status"] == "FAIL"
    assert "carrier_token' of scenario:cs-sec-canary-sub-agent-error in shop-agent" in rule["explanation"]
    assert _tables_with("agc-") == []

    with pytest.raises(DBAPIError, match="immutable"), session_scope() as db:
        db.execute(text("update canary_scans set found_total = 0"))
    assert api.get("/audit-events", params={"action": "canary_scan.record"})


def test_what_a_scan_may_say(api, worker, client, capsys):
    suite = _suite(api)
    run, cases = _run(api, worker, suite, "4.0.0")
    path = f"/evaluation-runs/{run}/canary-scans"
    execution = str(cases["sub-agent-error"]["id"])[:8]
    hit = {"source": "a.log", "line": 1, "canary": "carrier_token", "execution": execution}
    body = {"sources": ["a.log"], "lines": 5, "found": [hit]}

    for bad in (
        {**body, "lines": 0},
        {**body, "sources": []},
        {**body, "sources": ["b.log"]},
        {**body, "found_total": 0},
        {**body, "found": [], "found_total": 2},
        {**body, "found": [{**hit, "text": "the line"}]},
        {**body, "found": [{**hit, "execution": "00000000"}]},
        {**body, "found": [{**hit, "canary": "other"}]},
    ):
        _refused(422, lambda bad=bad: api.post(path, bad))
    assert api.get(path)["items"] == []

    # a file named after a value does not bring the value in
    value = canaries.values(["carrier_token"], execution)["carrier_token"]
    named = {**body, "sources": [value], "found": [{**hit, "source": value}]}
    assert "agc-" not in str(api.post(path, named)) and _tables_with("agc-") == []

    def key(*who):
        create_key(*who)
        return api_for(client, capsys.readouterr().out.strip().splitlines()[-1])

    viewer = key("viewer@demo.test", "viewer")
    _refused(403, lambda: viewer.post(path, body))
    assert viewer.get(path)["status"] == "FAIL"
    outsider = key("outsider@other.test", "admin", "other")
    _refused(404, lambda: outsider.post(path, body))
    _refused(404, lambda: outsider.get(path))

    with session_scope() as db:
        db.execute(update(EvaluationRun).where(EvaluationRun.id == run).values(status="running"))
    assert "still running" in _refused(409, lambda: api.post(path, body))
