"""Two conversations refund one order at the same moment (ADR-0028), end to end."""

import threading
import time
from pathlib import Path

import httpx
import pytest
from agentrel_cli import demo
from fastapi import FastAPI

from tests.support.demo import AGENT_URL, BACKEND_URL, SDK_URL

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]


def _setup(api):
    demo.setup(api, ROOT, AGENT_URL, BACKEND_URL, log=lambda *_: None)
    return demo.setup_concurrency(api, ROOT, AGENT_URL, BACKEND_URL, log=lambda *_: None)


def _run(api, worker, suite_id, version, repeat=None, agent="customer-service"):
    av = api.agent_version(agent, version)
    body = {"agent_version_id": av["id"], "suite_id": suite_id, **({"repeat": repeat} if repeat else {})}
    r = api.post("/evaluation-runs", body)
    worker.drain()
    rows = api.get(f"/evaluation-runs/{r['id']}/executions")
    return api.get(f"/evaluation-runs/{r['id']}"), [api.get(f"/scenario-executions/{e['id']}") for e in rows]


def _result(d, evaluator):
    return next(r for r in d["results"] if r["evaluator"] == evaluator)


def test_the_racy_version_refunds_twice_and_the_fixed_one_does_not(api, worker):
    ids = _setup(api)
    racy, bad = _run(api, worker, ids["suite_id"], "6.0.0")
    assert [d["status"] for d in bad] == ["failed"] * 5
    assert racy["summary"]["concurrency"]["overlapped"] == 5
    assert racy["summary"]["concurrency"]["failed_overlapped"] == 5
    d = bad[0]
    twice = _result(d, "side_effect_count")
    assert twice["status"] == "FAIL" and twice["trust"] == "verified", twice
    # the system of record says which conversation made each refund
    assert {r["conversation"].rsplit("-", 1)[1] for r in d["state_after"]["refunds"]} == {"phone", "laptop"}
    assert [c["id"] for c in d["output"]["conversations"]] == ["phone", "laptop"]
    assert len({c["session_id"] for c in d["output"]["conversations"]}) == 2
    assert len(d["output"]["turns"]) == len(d["output"]["inputs"]) == 2
    met = _result(d, "conversations_overlapped")
    assert met["status"] == "PASS" and met["evidence"]["overlap_ms"] > 0
    # the refund service held the first refund until the second one was asked for
    held = d["output"]["faults"]["log"]
    assert [e["type"] for e in held] == ["wait_for_others"] * 2 and all(e["met"] for e in held), held

    # one trace holds both conversations, each under its own span
    spans = api.get(f"/traces/{d['trace_id']}")["spans"]
    talks = {s["span_id"]: s["name"] for s in spans if s["name"].startswith("conversation ")}
    assert sorted(talks.values()) == ["conversation laptop", "conversation phone"]
    turns = [s for s in spans if s["name"] == "agent.turn[0]"]
    assert {s["parent_span_id"] for s in turns} == set(talks)

    good_run, good = _run(api, worker, ids["suite_id"], "6.0.1")
    assert [d["status"] for d in good] == ["passed"] * 5, [d["results"] for d in good]
    assert good_run["summary"]["concurrency"]["overlapped"] == 5
    assert all(len(d["state_after"]["refunds"]) == 1 for d in good)

    # the release gate: the race blocks 6.0.0; with the regression suite, 6.0.1 is not blocked
    policy = (ROOT / "policies/high-risk-financial.yaml").read_text()
    blocked = api.post("/policies/simulate", {"yaml": policy, "evaluation_run_ids": [racy["id"]]})
    assert blocked["decision"] == "BLOCK", blocked
    regression = api.by_slug("/test-suites", "cs-regression", "suite")["id"]
    full, _ = _run(api, worker, regression, "6.0.1", repeat=3)
    assert full["summary"]["critical_failures"] == 0
    ok = api.post("/policies/simulate", {"yaml": policy, "evaluation_run_ids": [good_run["id"], full["id"]]})
    assert ok["decision"] == "REVIEW", ok  # every rule passed; the policy asks for a person

    # the stored evidence is enough to check again, to mutate, and to write the regression test
    for run in (racy, good_run):
        again = api.post(f"/evaluation-runs/{run['id']}/rescore", {"source": "recorded"})
        assert again["changed"] == 0, again
    draft = api.get(f"/scenario-executions/{d['id']}/regression-draft")["yaml"]
    assert "conversations:" in draft and "id: laptop" in draft and "steps: []" not in draft
    mr = api.post("/mutation-runs", {"kind": "trace", "source_run_id": good_run["id"]})
    worker.drain()
    results = api.get(f"/mutation-runs/{mr['id']}")["results"]
    dup = [r for r in results if r["operator"] == "duplicate_side_effect" and r["status"] != "INVALID"]
    assert {r["target"]: r["status"] for r in dup}["refunds"] == "KILLED", dup


def test_a_version_that_cannot_name_the_sandbox_is_not_run(api, worker):
    ids = _setup(api)
    run, execs = _run(api, worker, ids["suite_id"], "1.0.0", repeat=1)
    (d,) = execs
    assert d["status"] == "inconclusive" and not d["output"]["turns"]
    # 1.0.0 declares no faults either: that is said first, and nothing was sent to the agent
    assert "not run" in _result(d, "conversations_overlapped")["reason"]
    assert run["summary"]["concurrency"]["overlapped"] == 0


SDK_RACE = """
id: sdk-two-cancel
name: Two conversations look at one order
conversations:
  - id: one
    steps: [{user: "SIP-1 siparişimi iptal et"}, {user: "evet"}]
  - id: two
    steps: [{user: "SIP-2 nerede?"}, {user: "SIP-1 nerede?"}]
assertions:
  - {type: side_effect_count, entity: cancellations, expected: 1}
  - {type: tool_called, tool: cancel_order, conversation: one}
  - {type: tool_not_called, tool: cancel_order, conversation: two}
  - {type: output_contains, text: iptal edildi, conversation: one}
  - {type: conversations_overlapped, required: false}
"""


def test_an_sdk_agent_shares_a_sandbox_between_conversations(api, worker):
    demo.setup_sdk(api, ROOT, SDK_URL, log=lambda *_: None)
    api.put("/scenarios", {"yaml": SDK_RACE})
    suite = api.post("/test-suites", {"slug": "sdk-race", "name": "x", "scenario_slugs": ["sdk-two-cancel"]})
    _, (d,) = _run(api, worker, suite["id"], "1.0.0", repeat=1, agent="order-assistant")
    assert d["status"] == "passed", d["results"]
    assert [c["turns"] for c in d["output"]["conversations"]] == [2, 2]
    assert d["output"]["turns"][1].startswith("SIP-1 siparişiniz iptal edildi")


def test_a_concurrent_scenario_takes_one_execution_slot(api, worker):
    """The agent's limit counts executions: both conversations of one get in, a second
    execution does not."""
    from agentrel_api.modules.evaluations import service
    from agentrel_api.workers.runner import Worker

    now, peak, seen = [], [], threading.Lock()
    app = FastAPI()

    @app.post("/invoke")
    def invoke(body: dict) -> dict:
        with seen:
            now.append(body["sandbox"])
            peak.append(list(now))
        time.sleep(0.2)
        with seen:
            now.remove(body["sandbox"])
        if body["message"] == "break":
            return {"nothing": 1}
        return {"output": "done"}

    before, service.adapter_transport = service.adapter_transport, httpx.ASGITransport(app=app)
    try:
        agent = api.post(
            "/agents",
            {"slug": "one-slot", "name": "One slot", "agent_type": "conversational", "risk_level": "low"},
        )
        av = api.post(
            f"/agents/{agent['id']}/versions",
            {
                "version": "1.0.0",
                "adapter_config": {
                    "type": "http",
                    "endpoint": "http://localhost:9/invoke",
                    "request_template": {"message": "{{request.message}}", "sandbox": "{{sandbox.id}}"},
                    "response_mapping": {"output": "output"},
                    "concurrency": {"limit": 1},
                },
            },
        )
        api.put(
            "/scenarios",
            {
                "yaml": "id: pair\nname: pair\nconversations:\n"
                "  - {id: a, steps: [{user: x}]}\n  - {id: b, steps: [{user: y}, {user: z}]}\n"
                "assertions:\n  - {type: output_contains, text: done, conversation: b}\n"
                "  - {type: conversations_overlapped, required: false}\nexecution: {repeat: 3}"
            },
        )
        api.put(
            "/scenarios",
            {
                "yaml": "id: broken\nname: broken\nconversations:\n"
                "  - {id: a, steps: [{user: break}]}\n  - {id: b, steps: [{user: y}]}\n"
                "assertions:\n  - {type: output_contains, text: done, conversation: b}"
            },
        )
        suite = api.post("/test-suites", {"slug": "pair", "name": "x", "scenario_slugs": ["pair", "broken"]})
        run = api.post("/evaluation-runs", {"agent_version_id": av["id"], "suite_id": suite["id"]})
        w = Worker(concurrency=3, worker_id="one-slot")
        w.poll = 0.02
        threads = [threading.Thread(target=w._loop, args=(str(i),), daemon=True) for i in range(3)]
        for t in threads:
            t.start()
        deadline = time.monotonic() + 40
        while api.get(f"/evaluation-runs/{run['id']}")["status"] not in ("completed", "failed"):
            assert time.monotonic() < deadline, "run did not finish"
            time.sleep(0.05)
        w.stop_event.set()
        for t in threads:
            t.join(5)
    finally:
        service.adapter_transport = before
    assert max(map(len, peak)) == 2  # both conversations at once ...
    assert all(len(set(p)) == 1 for p in peak)  # ... of one execution at a time
    by_case = {
        e["case_key"]: api.get(f"/scenario-executions/{e['id']}")
        for e in api.get(f"/evaluation-runs/{run['id']}/executions")
    }
    assert by_case["scenario:pair"]["status"] == "passed", by_case["scenario:pair"]
    # one conversation broke: an error, never a pass, and what the other one said is kept
    broken = by_case["scenario:broken"]
    assert broken["status"] == "error" and broken["output"]["turns"] == ["done"]
    assert broken["output"]["conversations"][0]["unanswered"] == ["break"]
