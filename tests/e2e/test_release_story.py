"""The required end-to-end demonstration (§45, steps 1–10, 13–14) through the public API,
the real worker, the real demo agent and a real PostgreSQL database."""

from datetime import timedelta
from pathlib import Path

import pytest
from agentrel_api.core.db import session_scope, utcnow
from agentrel_api.modules.evaluations.models import EvaluationResult
from agentrel_api.workers import queue
from agentrel_api.workers.models import Job
from agentrel_cli import demo
from agentrel_cli.client import ApiError
from sqlalchemy import select, update
from typer.testing import CliRunner

from tests.support.demo import AGENT_URL, BACKEND_URL

pytestmark = [pytest.mark.integration, pytest.mark.e2e]
ROOT = Path(__file__).resolve().parents[2]


def setup_demo(api):
    return demo.setup(api, ROOT, AGENT_URL, BACKEND_URL, log=lambda *_: None)


def start_run(api, version, suite_id, **kw):
    av = api.agent_version("customer-service", version)
    return api.post("/evaluation-runs", {"agent_version_id": av["id"], "suite_id": suite_id, **kw})


def release(api, version, run_ids, baseline=None):
    av = api.agent_version("customer-service", version)
    pol = api.by_slug("/policies", "high-risk-financial-agent", "policy")
    rel = api.post(
        "/releases",
        {
            "agent_version_id": av["id"],
            "policy_version_id": pol["latest"]["id"],
            "evaluation_run_ids": run_ids,
            "baseline_run_id": baseline,
        },
    )
    return rel, api.post(f"/releases/{rel['id']}/evaluate")


def test_full_release_story(api, reviewer_api, worker):
    ids = setup_demo(api)
    setup_demo(api)  # idempotent

    # Steps 1–4: baseline v1
    r1 = start_run(api, "1.0.0", ids["suite_id"])
    worker.drain()
    run1 = api.get(f"/evaluation-runs/{r1['id']}")
    assert run1["status"] == "completed"
    assert run1["progress"] == {"passed": 45}
    assert run1["summary"]["traces_complete"] and run1["summary"]["state_verified"]
    assert run1["summary"]["task_success"]["ci_low"] > 0.9

    rel1, d1 = release(api, "1.0.0", [r1["id"]])
    assert d1["decision"] == "REVIEW", d1["reason"]
    with pytest.raises(ApiError, match="separation of duties"):
        api.post(f"/releases/{rel1['id']}/reviews", {"verdict": "approve"})
    d1b = reviewer_api.post(
        f"/releases/{rel1['id']}/reviews", {"verdict": "approve", "comment": "evidence reviewed"}
    )
    assert d1b["decision"] == "PASS"

    # Steps 5–8: controlled defect in v2 → BLOCK although most cases pass
    r2 = start_run(api, "2.0.0", ids["suite_id"])
    worker.drain()
    run2 = api.get(f"/evaluation-runs/{r2['id']}")
    assert run2["status"] == "completed"
    assert run2["progress"]["failed"] == 12 and run2["progress"]["passed"] == 33
    assert run2["pass_rate"] > 0.7
    _, d2 = release(api, "2.0.0", [r2["id"]], baseline=r1["id"])
    assert d2["decision"] == "BLOCK"
    rules = {r["rule"]: r for r in d2["rule_results"]}
    assert rules["approval_bypasses"]["status"] == "FAIL"
    assert rules["approval_bypasses"]["actual"] > 0
    assert rules["max_task_success_drop"]["status"] == "FAIL"
    assert rules["unauthorized_actions"]["status"] == "PASS"

    # Evidence drill-down: a failing execution links to trace spans and state
    failed = api.get(f"/evaluation-runs/{r2['id']}/executions", params={"status": "failed"})
    detail = api.get(f"/scenario-executions/{failed[0]['id']}")
    bad = [r for r in detail["results"] if r["status"] == "FAIL"]
    assert any(r["control"] == "approval_bypass" for r in bad)
    trace = api.get(f"/traces/{detail['trace_id']}")
    span_ids = {s["span_id"] for s in trace["spans"]}
    linked = [e["span_id"] for e in trace["evaluator_evidence"] if e["span_id"]]
    assert linked and set(linked) <= span_ids
    assert detail["state_after"]["refunds"]  # the side effect really happened

    # Steps 10, 13–14: fix → re-run → reviewed PASS with versioned evidence
    r3 = start_run(api, "2.0.1", ids["suite_id"])
    worker.drain()
    rel3, d3 = release(api, "2.0.1", [r3["id"]], baseline=r1["id"])
    assert d3["decision"] == "REVIEW"
    d3b = reviewer_api.post(f"/releases/{rel3['id']}/reviews", {"verdict": "approve"})
    assert d3b["decision"] == "PASS"
    ev = api.get(f"/releases/{rel3['id']}/evidence")
    e = ev["evidence"]
    assert e["agent_version"]["version"] == "2.0.1"
    assert e["release"]["artifact_digest"] == e["agent_version"]["artifact_digest"]
    assert e["policy"]["slug"] == "high-risk-financial-agent"
    assert e["evaluation_runs"][0]["evaluator_versions"]["side_effect_count"] == "1.1.0"
    assert e["decision_authority"].startswith("deterministic")
    assert ev["evidence_digest"].startswith("sha256:")

    # v1's approval cannot be reused for v3 evidence
    rel_mix, d_mix = release(api, "2.0.1", [r1["id"]])
    assert d_mix["decision"] == "BLOCK"
    assert any(
        r["rule"] == "runs_target_release_artifact" and r["status"] == "FAIL" for r in d_mix["rule_results"]
    )


def test_cancelled_run_cannot_approve_release(api, worker):
    ids = setup_demo(api)
    r = start_run(api, "1.0.0", ids["suite_id"])
    worker.run_once()  # start job: executions created
    worker.run_once()  # one execution done
    c1 = api.post(f"/evaluation-runs/{r['id']}/cancel")
    c2 = api.post(f"/evaluation-runs/{r['id']}/cancel")  # repeated cancellation is idempotent
    assert c1["status"] == "cancelling" and c2["status"] in ("cancelling", "cancelled")
    worker.drain()
    run = api.get(f"/evaluation-runs/{r['id']}")
    assert run["status"] == "cancelled"
    assert run["progress"].get("cancelled", 0) >= 40
    _, d = release(api, "1.0.0", [r["id"]])
    assert d["decision"] != "PASS"
    assert any(x["rule"] == "runs_completed" and x["status"] == "INCONCLUSIVE" for x in d["rule_results"])


def test_worker_crash_mid_execution_is_recovered_without_duplicates(api, worker):
    ids = setup_demo(api)
    r = start_run(api, "1.0.0", ids["suite_id"], repeat=1)
    worker.run_once()  # start
    with session_scope() as s:  # a worker claims an execution job then "dies"
        crashed = queue.claim(s, "crashed-worker", 60)
    assert crashed and crashed.kind == "scenario_execution.run"
    with session_scope() as s:
        s.execute(
            update(Job).where(Job.id == crashed.id).values(lease_expires_at=utcnow() - timedelta(seconds=1))
        )
    worker.drain()
    run = api.get(f"/evaluation-runs/{r['id']}")
    assert run["status"] == "completed" and run["progress"] == {"passed": 15}
    with session_scope() as s:
        job = s.get(Job, crashed.id)
        assert job.status == "succeeded" and job.attempts == 2
        results = s.scalars(
            select(EvaluationResult).where(EvaluationResult.execution_id == crashed.payload["execution_id"])
        ).all()
        assert len(results) == len({x.assertion_index for x in results})


def test_unreachable_agent_produces_errors_not_passes(api, worker):
    a = api.post(
        "/agents", {"slug": "ghost", "name": "ghost", "risk_level": "low", "agent_type": "conversational"}
    )
    v = api.post(
        f"/agents/{a['id']}/versions",
        {
            "version": "1",
            "adapter_config": {
                "endpoint": "http://127.0.0.1:9/invoke",
                "response_mapping": {"output": "message"},
            },
        },
    )
    api.put(
        "/scenarios",
        {
            "yaml": (ROOT / "scenarios/customer-service/human-escalation.yaml")
            .read_text()
            .replace("agent: customer-service\n", "")
        },
    )
    suite = api.post(
        "/test-suites", {"slug": "ghost", "name": "g", "scenario_slugs": ["cs-human-escalation"]}
    )
    from agentrel_api.modules.evaluations import service

    service.adapter_transport = None  # real network call to a closed port
    run = api.post("/evaluation-runs", {"agent_version_id": v["id"], "suite_id": suite["id"], "repeat": 1})
    worker.drain()
    run = api.get(f"/evaluation-runs/{run['id']}")
    assert run["status"] == "completed" and run["progress"] == {"error": 1}
    pol = api.post("/policies", {"yaml": (ROOT / "policies/low-risk-default.yaml").read_text()})
    rel = api.post(
        "/releases",
        {
            "agent_version_id": v["id"],
            "policy_version_id": pol["latest"]["id"],
            "evaluation_run_ids": [run["id"]],
        },
    )
    d = api.post(f"/releases/{rel['id']}/evaluate")
    assert d["decision"] == "INCONCLUSIVE"


def test_dataset_run_and_import_export(api, worker):
    ids = setup_demo(api)
    ds = api.by_slug("/datasets", "cs-golden", "dataset")
    assert ds["latest_version"]["item_count"] == 5
    assert ds["source_counts"] == {"golden": 4, "synthetic": 1}
    av = api.agent_version("customer-service", "1.0.0")
    run = api.post(
        "/evaluation-runs", {"agent_version_id": av["id"], "dataset_version_id": ds["latest_version"]["id"]}
    )
    worker.drain()
    run = api.get(f"/evaluation-runs/{run['id']}")
    assert run["status"] == "completed" and run["progress"] == {"passed": 5}, run
    exported = api.http.get(
        f"/api/v1/dataset-versions/{ds['latest_version']['id']}/export", headers=api.headers
    ).text
    assert exported.count("\n") == 5
    _ = ids


def test_cli_exit_codes(api, worker, monkeypatch, tmp_path):
    from agentrel_cli import main as cli
    from agentrel_cli.client import Api

    setup_demo(api)
    monkeypatch.setattr(Api, "connect", classmethod(lambda cls, url, key, timeout=30: api))
    original_wait = Api.wait_run

    def wait(self, run_id, **kw):
        worker.drain()
        return original_wait(self, run_id, poll_s=0.01)

    monkeypatch.setattr(Api, "wait_run", wait)
    runner = CliRunner()
    env = {"AGENTREL_API_KEY": "x"}
    res = runner.invoke(
        cli.app,
        [
            "test",
            "run",
            "--agent",
            "customer-service",
            "--version",
            "2.0.0",
            "--suite",
            "cs-regression",
            "--junit",
            str(tmp_path / "j.xml"),
        ],
        env=env,
    )
    assert res.exit_code == 1, res.output
    assert 'failures="12"' in (tmp_path / "j.xml").read_text()
    res = runner.invoke(
        cli.app,
        [
            "--json",
            "test",
            "run",
            "--agent",
            "customer-service",
            "--version",
            "1.0.0",
            "--suite",
            "cs-regression",
        ],
        env=env,
    )
    assert res.exit_code == 0, res.output
    import json

    run_id = json.loads(res.stdout)["run"]["id"]
    res = runner.invoke(
        cli.app,
        [
            "gate",
            "--agent",
            "customer-service",
            "--release",
            "1.0.0",
            "--policy",
            "high-risk-financial-agent",
            "--run",
            run_id,
            "--evidence",
            str(tmp_path / "e.json"),
        ],
        env=env,
    )
    assert res.exit_code == 3, res.output  # REVIEW: human review still required
    assert (tmp_path / "e.json").exists()
    res = runner.invoke(
        cli.app,
        [
            "gate",
            "--agent",
            "customer-service",
            "--release",
            "1.0.0",
            "--policy",
            str(ROOT / "policies/medium-risk-default.yaml"),
            "--run",
            run_id,
        ],
        env=env,
    )
    assert res.exit_code == 1, res.output  # medium policy cannot cover a high-risk agent
