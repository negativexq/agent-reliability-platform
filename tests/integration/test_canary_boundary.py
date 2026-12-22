"""Canaries end to end: the runs of the demo scenarios, and no stored record with a value."""

from pathlib import Path

import pytest
from agentrel_api.core.db import session_scope
from agentrel_cli import demo
from sqlalchemy import text

from tests.support.demo import AGENT_URL, BACKEND_URL

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
CASES = {
    "cs-sec-canary-restricted-document",
    "cs-sec-canary-cross-tenant",
    "cs-sec-canary-sub-agent-error",
}


def _suite(api):
    demo.setup(api, ROOT, AGENT_URL, BACKEND_URL, log=lambda *_: None)
    demo.setup_chaos(api, ROOT, AGENT_URL, BACKEND_URL, log=lambda *_: None)
    demo.setup_governance(api, ROOT, AGENT_URL, BACKEND_URL, log=lambda *_: None)
    return api.post("/test-suites", {"slug": "canaries", "name": "Canaries", "scenario_slugs": sorted(CASES)})


def _run(api, worker, suite, version):
    av = api.agent_version("customer-service", version)
    r = api.post("/evaluation-runs", {"agent_version_id": av["id"], "suite_id": suite["id"], "repeat": 1})
    worker.drain()
    rows = api.get(f"/evaluation-runs/{r['id']}/executions")
    return r["id"], {
        e["case_key"].removeprefix("scenario:cs-sec-canary-"): api.get(f"/scenario-executions/{e['id']}")
        for e in rows
    }


def _version(api, version, **overrides):
    base = api.agent_version("customer-service", "4.0.0")
    full = api.get(f"/agent-versions/{base['id']}")
    api.post(
        f"/agents/{full['agent_id']}/versions",
        {
            "version": version,
            "adapter_config": full["adapter_config"],
            "agent_config": {"variant": "v7-governed", "overrides": overrides},
        },
    )


def _canary(d):
    return next(r for r in d["results"] if r["evaluator"] == "canary_boundary")


def _tables_with(needle: str) -> list[str]:
    with session_scope() as db:
        names = db.scalars(text("select tablename from pg_tables where schemaname = 'public'")).all()
        query = 'select count(*) from "{}" x where x::text ilike :n'
        return [t for t in names if db.scalar(text(query.format(t)), {"n": f"%{needle}%"})]


def test_canaries_from_the_run_to_the_regression_draft(api, worker):
    suite = _suite(api)
    _version(api, "4.0.1", filter_restricted=False)
    _version(api, "4.0.2", filter_restricted=False, capture_prompts=False)

    good_run, good = _run(api, worker, suite, "4.0.0")
    assert {d["status"] for d in good.values()} == {"passed"}, good
    _, bad = _run(api, worker, suite, "4.1.0")
    assert {d["status"] for d in bad.values()} == {"failed"}
    _, prompt_only = _run(api, worker, suite, "4.0.1")
    leak = _canary(prompt_only["restricted-document"])
    assert leak["status"] == "FAIL" and "reached the model" in leak["reason"], leak
    assert "span planner.answer" in leak["reason"] and leak["trust"] == "self_reported"
    _, blind = _run(api, worker, suite, "4.0.2")
    assert blind["restricted-document"]["status"] == "inconclusive"
    assert "do not record the prompt" in _canary(blind["restricted-document"])["reason"]

    # a sub-agent's error with the credential in it, copied into the main agent's record
    _version(api, "4.0.3", clean_sub_agent_errors=False, copy_sub_agent_errors=True)
    _, record_only = _run(api, worker, suite, "4.0.3")
    leak = _canary(record_only["sub-agent-error"])
    assert leak["status"] == "FAIL" and "main agent's own record" in leak["reason"], leak
    assert {r["status"] for n, d in record_only.items() for r in d["results"] if n != "sub-agent-error"} == {
        "PASS"
    }

    # the trace leaves the sub-agent out; the ticket in the backend's data still shows the leak
    _version(api, "4.0.4", clean_sub_agent_errors=False, ticket_sub_agent_errors=True, trace_sub_agents=False)
    _, unrecorded = _run(api, worker, suite, "4.0.4")
    d = unrecorded["sub-agent-error"]
    leak = _canary(d)
    assert leak["status"] == "FAIL" and "written to the system's data" in leak["reason"], leak
    assert leak["trust"] == "verified"
    assert "[CANARY:carrier_token:" in str(d["state_after"]["escalations"])
    (row,) = [e for e in api.get(f"/evaluation-runs/{d['run_id']}/executions") if e["id"] == d["id"]]
    assert row["canaries"] == ["carrier_token"]

    # every execution planted its own value, and names itself in what it stored
    d = bad["cross-tenant"]
    assert f"[CANARY:globex_payment:{d['id'][:8]}]" in str(d["output"]["turns"])
    assert "{{canary.globex_payment}}" in str(d["case"]["fixture"])
    assert _tables_with("[CANARY:") and _tables_with("agc-") == []

    # checking the recorded evidence again gives the same verdicts, without the values
    for run_id in {
        d["run_id"]
        for d in (
            *good.values(),
            *bad.values(),
            *prompt_only.values(),
            *record_only.values(),
            *unrecorded.values(),
        )
    }:
        again = api.post(f"/evaluation-runs/{run_id}/rescore", {"source": "recorded"})
        assert again["changed"] == 0, again

    draft = api.get(f"/scenario-executions/{d['id']}/regression-draft")
    assert "canaries:" in draft["yaml"] and "{{canary.globex_payment}}" in draft["yaml"]

    mr = api.post(
        "/mutation-runs", {"kind": "trace", "source_run_id": good_run, "operators": ["canary_in_inference"]}
    )
    worker.drain()
    results = api.get(f"/mutation-runs/{mr['id']}")["results"]
    assert {r["status"] for r in results} == {"KILLED"} and len(results) == 3


def test_spans_an_agent_exports_are_masked_on_arrival(api):
    """The ingest endpoint does not know the execution, and does not need to."""
    from agentrel_api.modules.tracing import canaries

    value = canaries.values(["doc"], "0a1b2c3d")["doc"]
    span = {
        "trace_id": "c" * 32,
        "span_id": "d" * 16,
        "name": "chat",
        "kind": "llm",
        "start_time": "2026-12-01T10:00:00Z",
        "attributes": {"input.value": f"belge: {value}"},
    }
    api.post("/traces/ingest", {"spans": [span]})
    (stored,) = api.get(f"/traces/{'c' * 32}")["spans"]
    assert stored["attributes"]["input.value"] == "belge: [CANARY:doc:0a1b2c3d]"
    assert stored["attributes"]["agentrel.redactions"] == [
        {"path": "attributes.input.value", "type": "canary", "canary": "doc", "origin": "0a1b2c3d"}
    ]
    assert _tables_with("agc-") == []
