"""A real run reports pass^k and an interval over scenarios, and a release gate reads them."""

from pathlib import Path

import pytest
from agentrel_cli import demo

from tests.support.demo import AGENT_URL, BACKEND_URL

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]

POLICY = """
id: consistent-release
risk_level: high
quality:
  task_success_rate: {min: 0.5, lower_bound_min: 0.5, interval: scenario_bootstrap}
consistency: {k: 3, min: 0.5}
evidence: {minimum_repeats: 3, require_complete_traces: false}
"""


def _run(api, worker, version: str) -> dict:
    suite = api.by_slug("/test-suites", "cs-regression", "suite")["id"]
    av = api.agent_version("customer-service", version)["id"]
    r = api.post("/evaluation-runs", {"agent_version_id": av, "suite_id": suite, "repeat": 3})
    worker.drain()
    return api.get(f"/evaluation-runs/{r['id']}")


def test_a_run_reports_pass_k_and_the_gate_uses_it(api, worker):
    demo.setup(api, ROOT, AGENT_URL, BACKEND_URL, log=lambda *_: None)
    run = _run(api, worker, "2.0.0")  # the demo's defective version
    s = run["summary"]
    cases = s["per_case"]
    assert all(c["conclusive"] <= c["n"] == 3 for c in cases)
    pk = {p["k"]: p for p in s["pass_k"]}
    assert set(pk) == {1, 2, 3} and pk[1]["scenarios"] == len(cases)
    assert pk[1]["value"] >= pk[2]["value"] >= pk[3]["value"]  # all of k tries passing gets rarer
    by = s["task_success_by_scenario"]
    ts = s["task_success"]
    assert (by["successes"], by["n"]) == (ts["successes"], ts["n"])
    assert by["ci_low"] <= ts["ci_low"] and by["ci_high"] >= ts["ci_high"]  # never narrower

    pol = api.post("/policies", {"yaml": POLICY})
    rel = api.post(
        "/releases",
        {
            "agent_version_id": run["agent_version"]["id"],
            "policy_version_id": pol["latest"]["id"],
            "evaluation_run_ids": [run["id"]],
        },
    )
    dec = api.post(f"/releases/{rel['id']}/evaluate")
    rules = {r["rule"]: r for r in dec["rule_results"]}
    c = rules["consistency"]
    assert c["actual"] == pytest.approx(pk[3]["value"]) and c["expected"] == "pass^3 >= 0.5"
    assert c["status"] == ("PASS" if pk[3]["value"] >= 0.5 else "FAIL")
    t = rules["task_success_rate"]
    assert t["evidence"]["by_scenario"]["ci_low"] == pytest.approx(by["ci_low"])
    assert f"over {by['scenarios']} scenarios" in t["explanation"]
