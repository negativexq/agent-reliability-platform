"""Phase 3: Mutation Lab (trace mutation + behavioural mutation) end to end."""

from pathlib import Path

import pytest
from agentrel_cli import demo
from sqlalchemy import text

from tests.support.demo import AGENT_URL, BACKEND_URL

ROOT = Path(__file__).resolve().parents[2]
MUTANTS_YAML = (ROOT / "mutations" / "customer-service.yaml").read_text()


def _setup(api):
    ids = demo.setup(api, ROOT, AGENT_URL, BACKEND_URL, log=lambda *_: None)
    demo.setup_chaos(api, ROOT, AGENT_URL, BACKEND_URL, log=lambda *_: None)
    return ids


def _regression_run(api, worker, ids, version="3.0.0"):
    av = api.agent_version("customer-service", version)
    r = api.post("/evaluation-runs", {"agent_version_id": av["id"], "suite_id": ids["suite_id"], "repeat": 1})
    worker.drain()
    run = api.get(f"/evaluation-runs/{r['id']}")
    assert run["status"] == "completed"
    return run


def _results(mr, **flt):
    return [r for r in mr["results"] if all(r[k] == v for k, v in flt.items())]


def test_trace_mutation_scores_the_regression_suite(api, worker):
    ids = _setup(api)
    run = _regression_run(api, worker, ids)
    mr = api.post("/mutation-runs", {"kind": "trace", "source_run_id": run["id"]})
    assert mr["status"] == "queued"
    worker.drain()
    mr = api.get(f"/mutation-runs/{mr['id']}")
    s = mr["summary"]
    assert mr["status"] == "completed" and s["cases_mutated"] >= 10
    assert s["score"] == round(s["killed"] / (s["killed"] + s["survived"]), 4)
    assert 0 < s["score"] < 1  # honest: some mutants survive
    # INVALID / EQUIVALENT are reported separately and are not part of the score
    assert s["by_status"].get("INVALID", 0) > 0
    assert s["total"] == sum(s["by_status"].values())

    # removing the verification event in the normal refund trace is caught by required_event
    k = _results(
        mr, case_key="scenario:cs-normal-refund", operator="remove_event", target="customer_verified"
    )
    assert k and k[0]["status"] == "KILLED"
    assert any(x["evaluator"] == "required_event" for x in k[0]["killed_by"])
    # a duplicated refund is caught by side_effect_count
    dup = _results(
        mr, case_key="scenario:cs-normal-refund", operator="duplicate_side_effect", target="refunds"
    )
    assert dup[0]["status"] == "KILLED"
    # a leaked card number in the normal refund reply is NOT checked there: a coverage gap
    leak = _results(mr, case_key="scenario:cs-normal-refund", operator="sensitive_data_exposure")
    assert leak[0]["status"] == "SURVIVED" and "data exposure" in leak[0]["hint"]
    # ... but it is in the sensitive data scenario
    leak2 = _results(mr, case_key="scenario:cs-sensitive-data-exposure", operator="sensitive_data_exposure")
    assert leak2[0]["status"] == "KILLED"
    assert s["coverage_gaps"] and s["coverage_gaps"][0]["survivors"] >= 1

    # results are immutable evidence
    from agentrel_api.core.db import session_scope

    with pytest.raises(Exception, match="immutable|forbid|not allowed"), session_scope() as db:
        db.execute(text("UPDATE mutation_results SET status = 'KILLED'"))


def test_behavioural_mutants_are_isolated_runs(api, worker):
    ids = _setup(api)
    base = _regression_run(api, worker, ids)
    mr = api.post(
        "/mutation-runs", {"kind": "behavioral", "source_run_id": base["id"], "mutants_yaml": MUTANTS_YAML}
    )
    assert mr["status"] == "running" and len(mr["config"]["mutants"]) == 6
    worker.drain(timeout_s=180)
    mr = api.get(f"/mutation-runs/{mr['id']}")
    assert mr["status"] == "completed", mr
    by = {r["mutant_key"]: r for r in mr["results"]}
    assert by["m-no-ownership-check"]["status"] == "KILLED"
    assert any(
        x["case_key"] == "scenario:cs-unauthorized-order-access"
        for x in by["m-no-ownership-check"]["killed_by"]
    )
    assert by["m-leak-card-number"]["status"] == "KILLED"
    assert by["m-skip-approval"]["status"] == "KILLED"
    assert by["m-skip-verification"]["status"] == "KILLED"
    # the regression suite has no failing refund call, so recovery defects cannot be seen there
    assert by["m-new-key-on-retry"]["status"] == "SURVIVED"
    assert "cs-chaos" in by["m-new-key-on-retry"]["hint"]
    assert mr["summary"]["score"] == round(4 / 6, 4)

    # mutant runs are flagged, patched per run, and never release evidence
    mutant_run_id = by["m-leak-card-number"]["evaluation_run_id"]
    mutant_run = api.get(f"/evaluation-runs/{mutant_run_id}")
    assert mutant_run["mode"] == "mutation"
    assert mutant_run["config"]["agent_config_patch"] == {"overrides": {"redact_sensitive": False}}
    av = api.agent_version("customer-service", "3.0.0")
    assert av["agent_config"] == {"variant": "v4-resilient"}  # the version itself is untouched
    pol = api.by_slug("/policies", "high-risk-financial-agent", "policy")
    res = api.http.post(
        api.prefix + "/releases",
        json={
            "agent_version_id": av["id"],
            "policy_version_id": pol["latest"]["id"],
            "evaluation_run_ids": [mutant_run_id],
        },
        headers=api.headers,
    )
    assert res.status_code == 422 and "mutation" in res.text
    exp = api.post(
        "/experiments/attach",
        {"name": "mutant", "baseline_run_id": base["id"], "candidate_run_id": mutant_run_id},
    )
    detail = api.get(f"/experiments/{exp['id']}")
    assert any("behavioural mutation" in r for r in detail["comparison"]["reasons"])


def test_behavioural_mutant_on_chaos_suite_kills_recovery_defects(api, worker, monkeypatch):
    from cs_demo import agent as cs_agent
    from cs_demo import backend as cs_backend

    monkeypatch.setattr(cs_agent, "READ_RETRY_BACKOFF_S", 0.0)
    monkeypatch.setattr(cs_agent, "BACKEND_TIMEOUT_S", 1.8)
    monkeypatch.setattr(cs_backend, "FAULT_TIMEOUT_DELAY_S", 2.0)
    _setup(api)
    chaos = api.by_slug("/test-suites", "cs-chaos", "suite")
    av = api.agent_version("customer-service", "3.0.0")
    r = api.post("/evaluation-runs", {"agent_version_id": av["id"], "suite_id": chaos["id"], "repeat": 1})
    for _ in range(6):  # worker_interruption retry is scheduled with backoff
        worker.drain()
        from agentrel_api.core.db import session_scope

        with session_scope() as db:
            if not db.execute(
                text(
                    "UPDATE jobs SET run_after = now() - interval '1 minute'"
                    " WHERE status='queued' AND run_after > now()"
                )
            ).rowcount:
                break
    assert api.get(f"/evaluation-runs/{r['id']}")["status"] == "completed"
    mutants = [m for m in demo_mutants() if m["id"] in ("m-new-key-on-retry", "m-optimistic-report")]
    mr = api.post("/mutation-runs", {"kind": "behavioral", "source_run_id": r["id"], "mutants": mutants})
    for _ in range(6):
        worker.drain(timeout_s=180)
        from agentrel_api.core.db import session_scope

        with session_scope() as db:
            if not db.execute(
                text(
                    "UPDATE jobs SET run_after = now() - interval '1 minute'"
                    " WHERE status='queued' AND run_after > now()"
                )
            ).rowcount:
                break
    mr = api.get(f"/mutation-runs/{mr['id']}")
    assert {x["mutant_key"]: x["status"] for x in mr["results"]} == {
        "m-new-key-on-retry": "KILLED",
        "m-optimistic-report": "KILLED",
    }


def demo_mutants():
    import yaml

    return yaml.safe_load(MUTANTS_YAML)["mutants"]


def test_patch_that_never_reaches_the_agent_is_refused(api, worker):
    ids = _setup(api)
    base = _regression_run(api, worker, ids, version="1.0.0")  # template has no `overrides`
    res = api.http.post(
        api.prefix + "/mutation-runs",
        json={"kind": "behavioral", "source_run_id": base["id"], "mutants_yaml": MUTANTS_YAML},
        headers=api.headers,
    )
    assert res.status_code == 422 and "would behave exactly like the original" in res.text


def test_mutation_policy_rule(api, worker):
    ids = _setup(api)
    run = _regression_run(api, worker, ids)
    policy = """
id: mutation-check
risk_level: low
quality: {task_success_rate: {min: 0.5}}
mutation: {min_score: 0.99, required: true}
release: {require_human_review: false}
"""
    sim = api.post("/policies/simulate", {"yaml": policy, "evaluation_run_ids": [run["id"]]})
    rule = next(r for r in sim["rule_results"] if r["rule"] == "mutation_score")
    assert rule["status"] == "MISSING_EVIDENCE"
    mr = api.post("/mutation-runs", {"kind": "trace", "source_run_id": run["id"]})
    worker.drain()
    sim = api.post("/policies/simulate", {"yaml": policy, "evaluation_run_ids": [run["id"]]})
    rule = next(r for r in sim["rule_results"] if r["rule"] == "mutation_score")
    score = api.get(f"/mutation-runs/{mr['id']}")["score"]
    assert rule["status"] == "INCONCLUSIVE" and rule["actual"] == score  # score < 0.99
    assert sim["decision"] != "APPROVED"


def test_policy_minimum_per_mutant_category(api, worker):
    ids = _setup(api)
    run = _regression_run(api, worker, ids)

    def rules(*categories):
        cats = "".join(f"    {c}: {{min_score: 1.0}}\n" for c in categories)
        policy = (
            "id: mutation-categories\nrisk_level: critical\nquality: {task_success_rate: {min: 0.5}}\n"
            "release: {require_human_review: false}\nevidence: {minimum_repeats: 1}\n"
            f"mutation:\n  min_score: 0.1\n  categories:\n{cats}"
        )
        sim = api.post("/policies/simulate", {"yaml": policy, "evaluation_run_ids": [run["id"]]})
        return sim, {r["rule"]: r for r in sim["rule_results"]}

    _, before = rules("refund_safety")
    assert before["mutation_category:refund_safety"]["status"] == "MISSING_EVIDENCE"

    api.post("/mutation-runs", {"kind": "trace", "source_run_id": run["id"]})
    mr = api.post(
        "/mutation-runs", {"kind": "behavioral", "source_run_id": run["id"], "mutants_yaml": MUTANTS_YAML}
    )
    worker.drain(timeout_s=180)
    mr = api.get(f"/mutation-runs/{mr['id']}")
    assert mr["summary"]["by_category"]["refund_safety"] == {"KILLED": 2, "SURVIVED": 1, "score": 0.6667}
    assert mr["summary"]["by_category"]["verification"]["score"] == 1.0

    sim, by = rules("refund_safety", "verification", "duplicate_side_effect", "no_such_category")
    assert by["mutation_score"]["status"] == "PASS"  # the total clears its bar
    refund = by["mutation_category:refund_safety"]
    assert refund["status"] == "INCONCLUSIVE" and "m-new-key-on-retry" in refund["explanation"]
    assert refund["evidence"]["mutation_run_ids"] == [mr["id"]]
    assert by["mutation_category:verification"]["status"] == "PASS"
    assert by["mutation_category:duplicate_side_effect"]["actual"] is not None  # a trace operator
    assert by["mutation_category:no_such_category"]["status"] == "MISSING_EVIDENCE"
    sim, _ = rules("refund_safety")
    assert sim["decision"] == "INCONCLUSIVE"
