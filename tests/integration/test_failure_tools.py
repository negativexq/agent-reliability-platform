"""Turning failures into regression scenarios, grouping failures by cause, and re-scoring
recorded executions, through the public API, the real worker and PostgreSQL."""

from pathlib import Path

import pytest
import yaml
from agentrel_cli import demo

from tests.support.demo import AGENT_URL, BACKEND_URL

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]


def _setup(api):
    return demo.setup(api, ROOT, AGENT_URL, BACKEND_URL, log=lambda *_: None)


def _run(api, version, suite_id, agent="customer-service", **kw):
    av = api.agent_version(agent, version)
    return api.post("/evaluation-runs", {"agent_version_id": av["id"], "suite_id": suite_id, **kw})


def _failed(api, run_id):
    return api.get(f"/evaluation-runs/{run_id}/executions", params={"status": "failed"})


def test_simulated_failure_becomes_a_deterministic_regression_scenario(api, worker):
    ids = _setup(api)
    r2 = _run(api, "2.0.0", ids["simulation_suite_id"], repeat=1)
    worker.drain()
    failed = _failed(api, r2["id"])
    assert failed, "v2 is expected to fail a simulation scenario"
    ex = api.get(f"/scenario-executions/{failed[0]['id']}")

    draft = api.get(f"/scenario-executions/{ex['id']}/regression-draft")
    spec = yaml.safe_load(draft["yaml"])
    assert spec["id"] == draft["scenario_id"] and "regression" in spec["tags"]
    assert "simulation" not in spec  # frozen into scripted turns
    assert [s["user"] for s in spec["steps"]] == ex["output"]["inputs"]
    assert all(a["type"] != "simulation_termination" for a in spec["assertions"])
    assert draft["failed_checks"] and draft["notes"]

    api.post("/scenarios", {"yaml": draft["yaml"]})
    suite = api.post(
        "/test-suites", {"slug": "regressions", "name": "r", "scenario_slugs": [draft["scenario_id"]]}
    )
    bad = _run(api, "2.0.0", suite["id"], repeat=1)
    good = _run(api, "1.0.0", suite["id"], repeat=1)
    worker.drain()
    assert api.get(f"/evaluation-runs/{bad['id']}")["progress"] == {"failed": 1}  # still reproduces
    assert api.get(f"/evaluation-runs/{good['id']}")["progress"] == {"passed": 1}


def test_regression_draft_unknown_execution_is_404(api):
    from agentrel_cli.client import ApiError

    with pytest.raises(ApiError) as e:
        api.get("/scenario-executions/00000000-0000-0000-0000-000000000000/regression-draft")
    assert e.value.status == 404


def test_failure_groups_collapse_the_same_cause_across_scenarios(api, worker):
    ids = _setup(api)
    run = _run(api, "2.0.0", ids["suite_id"], repeat=1)
    worker.drain()
    failed = api.get(f"/evaluation-runs/{run['id']}/executions", params={"status": "failed"})
    out = api.get(f"/evaluation-runs/{run['id']}/failure-groups")
    assert out["failing_executions"] >= len(failed) > 0
    groups = out["groups"]
    assert groups and all(g["executions"] >= 1 and g["scenarios"] for g in groups)
    # Each failing result belongs to exactly one group.
    total = 0
    for f in failed:
        d = api.get(f"/scenario-executions/{f['id']}")
        total += sum(1 for r in d["results"] if r["status"] in ("FAIL", "ERROR"))
    assert sum(sum(g["statuses"].values()) for g in groups) == total
    # Fewer groups than failing results: same causes were merged.
    assert len(groups) <= total
    assert len({g["key"] for g in groups}) == len(groups)


def test_signature_removes_variable_parts():
    from agentrel_api.modules.evaluations.grouping import signature

    a = signature("refunds: 1 matching side effects on ORD-200, expected 0")
    b = signature("refunds: 3 matching side effects on ORD-310, expected 0")
    assert a == b
    assert signature("output does not contain any of ['süresi doldu']") == signature(
        "output does not contain any of ['bekleme süresi']"
    )
    # A different tool is a different cause.
    assert signature("tool 'execute_refund' was called") != signature("tool 'cancel_order' was called")
