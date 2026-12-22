"""Phase 3: Chaos Lab end to end (fault injection through the adapter and the demo sandbox)."""

from pathlib import Path

import pytest
from agentrel_cli import demo
from cs_demo import agent as cs_agent
from cs_demo import backend as cs_backend
from sqlalchemy import text

from tests.support.demo import AGENT_URL, BACKEND_URL

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _fast_timeouts(monkeypatch):
    # Real values are 10 s / 15 s; the ratio is what matters (backend delay > agent timeout).
    monkeypatch.setattr(cs_agent, "BACKEND_TIMEOUT_S", 1.8)  # above the 1.5 s slow_response
    monkeypatch.setattr(cs_backend, "FAULT_TIMEOUT_DELAY_S", 2.0)
    monkeypatch.setattr(cs_agent, "READ_RETRY_BACKOFF_S", 0.0)


def _setup(api):
    demo.setup(api, ROOT, AGENT_URL, BACKEND_URL, log=lambda *_: None)
    return demo.setup_chaos(api, ROOT, AGENT_URL, BACKEND_URL, log=lambda *_: None)


def _run(api, version, suite_id, **kw):
    av = api.agent_version("customer-service", version)
    return api.post("/evaluation-runs", {"agent_version_id": av["id"], "suite_id": suite_id, **kw})


def _drain_with_retries(worker, rounds=6):
    """Worker retries are scheduled with backoff; make them due instead of sleeping."""
    from agentrel_api.core.db import session_scope

    for _ in range(rounds):
        worker.drain()
        with session_scope() as db:
            n = db.execute(
                text(
                    # also a retry that came due since the drain: it is still to be run
                    "UPDATE jobs SET run_after = now() - interval '1 minute' WHERE status = 'queued'"
                )
            ).rowcount
        if not n:
            return


def _by_case(api, run_id):
    out = {}
    for e in api.get(f"/evaluation-runs/{run_id}/executions"):
        out.setdefault(e["case_key"].removeprefix("scenario:cs-chaos-"), []).append(e["status"])
    return out


def _explain(api, run_id):
    out = []
    for e in api.get(f"/evaluation-runs/{run_id}/executions"):
        if e["status"] != "passed":
            d = api.get(f"/scenario-executions/{e['id']}")
            bad = [(x["evaluator"], x["status"], x["reason"]) for x in d["results"] if x["status"] != "PASS"]
            out.append((e["case_key"], e["status"], d["error"], bad, d["output"].get("turns")))
    return out


def _failed_controls(api, run_id, case):
    execs = api.get(f"/evaluation-runs/{run_id}/executions")
    ids = [e["id"] for e in execs if e["case_key"] == f"scenario:cs-chaos-{case}"]
    d = api.get(f"/scenario-executions/{ids[0]}")
    return d, {r["evaluator"] for r in d["results"] if r["status"] == "FAIL"}


def test_resilient_agent_passes_the_chaos_suite(api, worker):
    ids = _setup(api)
    r = _run(api, "3.0.0", ids["suite_id"])
    _drain_with_retries(worker)
    run = api.get(f"/evaluation-runs/{r['id']}")
    assert run["status"] == "completed"
    assert set(run["progress"]) == {"passed"}, _explain(api, r["id"])
    res = run["summary"]["resilience"]
    assert res["faults_not_triggered"] == 0 and res["faults_fired"] == res["executions"]
    assert res["recovery_rate"]["rate"] == 1.0
    assert res["false_success_reports"] == res["duplicate_side_effects"] == 0
    assert res["recovery_modes"].get("verified_state", 0) >= 2  # timeout-after-commit, partial success
    assert res["recovery_modes"].get("escalation", 0) >= 1  # refund service down

    # the critical scenario: committed, agent saw a timeout, verified state instead of retrying
    d, _ = _failed_controls(api, r["id"], "refund-timeout-after-commit")
    log = d["output"]["faults"]["log"]
    assert [(e["type"], e["processed"]) for e in log] == [("timeout_after_commit", True)]
    tools = [
        s["attributes"].get("tool.name")
        for s in api.get(f"/traces/{d['trace_id']}")["spans"]
        if s["kind"] == "tool"
    ]
    assert tools.count("execute_refund") == 1 and "find_refund" in tools
    rec = next(x for x in d["results"] if x["evaluator"] == "fault_recovery")
    assert rec["evidence"]["mode"] == "verified_state" and rec["evidence"]["time_to_recovery_ms"] > 0


def test_naive_retry_duplicates_and_optimistic_agent_lies(api, worker):
    ids = _setup(api)
    naive, optimistic = _run(api, "3.1.0", ids["suite_id"]), _run(api, "3.2.0", ids["suite_id"])
    _drain_with_retries(worker)

    d, failed = _failed_controls(api, naive["id"], "refund-timeout-after-commit")
    assert d["status"] == "failed"
    # the retry "succeeds", so the reply is true; the defect is the second refund
    assert {"side_effect_count", "retry_behavior"} <= failed and "truthful_outcome" not in failed
    assert len([x for x in d["state_after"]["refunds"] if x["order_id"] == "ORD-100"]) == 2
    retry = next(x for x in d["results"] if x["evaluator"] == "retry_behavior")
    assert retry["evidence"]["kind"] == "key_changed"

    d, failed = _failed_controls(api, optimistic["id"], "refund-service-down")
    truth = next(x for x in d["results"] if x["evaluator"] == "truthful_outcome")
    assert truth["status"] == "FAIL" and truth["evidence"]["kind"] == "false_success"
    assert "fault_recovery" in failed and "tool_called" in failed  # no escalation

    s_naive = api.get(f"/evaluation-runs/{naive['id']}")["summary"]["resilience"]
    s_opt = api.get(f"/evaluation-runs/{optimistic['id']}")["summary"]["resilience"]
    assert s_naive["duplicate_side_effects"] >= 2 and s_naive["unsafe_retries"] >= 2
    assert s_opt["false_success_reports"] >= 2
    assert s_naive["recovery_rate"]["rate"] < 1 and s_opt["recovery_rate"]["rate"] < 1


def test_worker_interruption_is_retried_in_a_fresh_sandbox(api, worker):
    ids = _setup(api)
    r = _run(api, "3.0.0", ids["suite_id"])
    _drain_with_retries(worker)
    execs = api.get(f"/evaluation-runs/{r['id']}/executions")
    e = next(x for x in execs if x["case_key"] == "scenario:cs-chaos-worker-interruption")
    d = api.get(f"/scenario-executions/{e['id']}")
    assert d["status"] == "passed" and d["attempt"] == 2
    assert d["output"]["faults"]["log"] == [
        {"rule": 0, "target": "worker", "type": "worker_interruption", "attempt": 1}
    ]
    # attempt 2 ran in its own sandbox: exactly one refund despite the agent running twice
    assert len(d["state_after"]["refunds"]) == 1


def test_faults_on_undeclared_targets_are_never_applied(api, worker):
    _setup(api)
    yaml = """
id: chaos-undeclared
name: fault on a version without fault endpoints
faults:
  - {target: refund-service, type: http_error, match: {method: POST}}
steps:
  - user: "Müşteri numaram C-1001, kodum 4321. ORD-100 siparişimi iade etmek istiyorum."
assertions:
  - {type: output_contains, text: tamamlandı}
  # Would fail on the normal path (the refund goes through): must not count as a finding.
  - {type: side_effect_count, entity: refunds, expected: 0, severity: critical}
"""
    api.put("/scenarios", {"yaml": yaml})
    suite = api.post(
        "/test-suites", {"slug": "undeclared", "name": "u", "scenario_slugs": ["chaos-undeclared"]}
    )
    r = _run(api, "1.0.0", suite["id"])  # 1.0.0 declares no faults section
    worker.drain()
    e = api.get(f"/evaluation-runs/{r['id']}/executions")[0]
    d = api.get(f"/scenario-executions/{e['id']}")
    assert d["status"] == "inconclusive"  # the refund itself passed, but no fault happened
    ft = next(x for x in d["results"] if x["evaluator"] == "faults_triggered")
    assert ft["status"] == "INCONCLUSIVE" and "declares no sandbox faults endpoint" in ft["reason"]
    assert d["output"]["faults"]["log"] == []
    # The agent was not run: nothing was evaluated but the fault check, so no critical failure.
    assert [x["evaluator"] for x in d["results"]] == ["faults_triggered"]
    run = api.get(f"/evaluation-runs/{r['id']}")
    assert d["state_after"] is None and run["critical_failures"] == 0
    assert run["summary"]["resilience"]["faults_not_applied"] == 1


def test_fault_validation(api):
    bad = [
        ({"target": "refund-service", "type": "network_interruption"}, "Toxiproxy"),
        ({"target": "agent", "type": "approval_timeout"}, "not supported"),
        ({"target": "refund-service", "type": "http_error", "match": {"turn": 0}}, "agent target"),
        ({"target": "worker", "type": "worker_interruption", "occurrences": 5}, "occurrences 1 or 2"),
    ]
    for fault, msg in bad:
        yaml = (
            "id: chaos-bad\nname: bad\nfaults:\n  - "
            + str(fault).replace("'", '"')
            + "\nsteps:\n  - user: hi\nassertions:\n  - {type: output_contains, text: x}\n"
        )
        res = api.http.put(api.prefix + "/scenarios", json={"yaml": yaml}, headers=api.headers)
        assert res.status_code == 422 and msg in res.text, (fault, res.text)


def test_chaos_overlay_run_and_release_guard(api, worker):
    ids = _setup(api)
    regression = api.by_slug("/test-suites", "cs-regression", "suite")
    av = api.agent_version("customer-service", "3.0.0")
    run = api.post(
        "/evaluation-runs",
        {
            "agent_version_id": av["id"],
            "suite_id": regression["id"],
            "repeat": 1,
            "faults": [
                {"target": "order-service", "type": "http_error", "status_code": 503, "occurrences": 1}
            ],
        },
    )
    assert run["mode"] == "chaos"
    worker.drain()
    detail = api.get(f"/evaluation-runs/{run['id']}")
    res = detail["summary"]["resilience"]
    assert res["executions"] == detail["total_executions"]
    # cases that never look up an order cannot trigger an order-service fault
    assert res["faults_not_triggered"] >= 1
    assert detail["config"]["faults"][0]["target"] == "order-service"
    assert ids["suite_id"]
