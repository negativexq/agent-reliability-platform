"""An agent that exports its spans itself (`trace.source: ingest`): the execution waits for them,
checks the tool path on them and makes the trace its own; spans that arrive after scoring are
refused for that trace only, never for the rest of an exporter's batch."""

import secrets
import threading
import time

import httpx
import pytest
from fastapi import FastAPI, Request

from tests.conftest import ADMIN

pytestmark = pytest.mark.integration

SCENARIO = """
id: exported-spans
name: The agent's exported tool span is read
category: functional
steps:
  - user: "cancel order 5"
assertions:
  - {type: tool_called, tool: cancel_order}
  - {type: tool_not_called, tool: request_refund}
execution: {repeat: 1, timeout_seconds: 30}
"""


def _exporting_agent(client, emit: bool, delay_s: float = 0.3) -> FastAPI:
    """Answers at once and exports a tool span into the received trace a moment later, the way
    an OpenTelemetry batch exporter does: no kind, a `tool.name`, its own status word."""
    app = FastAPI()

    @app.post("/chat")
    async def chat(request: Request) -> dict:
        _, trace_id, parent, _ = request.headers["traceparent"].split("-")

        def export() -> None:
            now = time.time()
            span = {
                "trace_id": trace_id,
                "span_id": secrets.token_hex(8),
                "parent_span_id": parent,
                "name": "tool.execute",
                "start_time": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now)) + "Z",
                "end_time": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now + 1)) + "Z",
                "attributes": {"tool.name": "cancel_order", "tool.status": "executed"},
            }
            r = client.post(
                "/api/v1/traces/ingest", json={"spans": [span]}, headers={"Authorization": f"Bearer {ADMIN}"}
            )
            assert r.status_code == 202, r.text

        if emit:
            threading.Timer(delay_s, export).start()
        return {"message": "Order #5 is now cancelled."}

    return app


def _run(api, client, emit: bool, wait_seconds: float = 3) -> dict:
    from agentrel_api.modules.evaluations import service
    from agentrel_api.workers.runner import Worker

    service.adapter_transport = httpx.ASGITransport(app=_exporting_agent(client, emit))
    try:
        agent = api.post(
            "/agents",
            {"slug": "exporter", "name": "Exporter", "risk_level": "low", "agent_type": "tool_calling"},
        )
        av = api.post(
            f"/agents/{agent['id']}/versions",
            {
                "version": "1.0.0",
                "adapter_config": {
                    "type": "http",
                    "endpoint": "http://localhost:9/chat",
                    "response_mapping": {"output": "message"},
                    "trace": {"source": "ingest", "wait_seconds": wait_seconds, "quiet_seconds": 0.5},
                },
            },
        )
        api.put("/scenarios", {"yaml": SCENARIO})
        suite = api.post("/test-suites", {"slug": "exp", "name": "e", "scenario_slugs": ["exported-spans"]})
        run = api.post("/evaluation-runs", {"agent_version_id": av["id"], "suite_id": suite["id"]})
        Worker(concurrency=1, worker_id="exporter").drain(timeout_s=30)
    finally:
        service.adapter_transport = None
    (ex,) = api.get(f"/evaluation-runs/{run['id']}/executions")
    return api.get(f"/scenario-executions/{ex['id']}")


def test_exported_spans_are_waited_for_checked_and_the_trace_becomes_the_executions(api, client):
    started = time.monotonic()
    d = _run(api, client, emit=True)
    assert [r["status"] for r in d["results"]] == ["PASS", "PASS"], d["results"]
    assert time.monotonic() - started < 10  # the wait ended once the spans stopped arriving

    t = api.get(f"/traces/{d['trace_id']}")
    assert t["source"] == "evaluation" and t["execution"]["id"] == d["id"]
    tool = next(s for s in t["spans"] if s["kind"] == "tool")
    assert tool["attributes"]["tool.status"] == "completed"
    assert tool["attributes"]["tool.status_reported"] == "executed"
    assert {s["attributes"].get("agentrel.source") for s in t["spans"]} == {"platform", None}
    assert t["span_count"] == len(t["spans"])


def test_no_exported_span_leaves_the_tool_path_unobserved(api, client):
    d = _run(api, client, emit=False, wait_seconds=1)
    assert [r["status"] for r in d["results"]] == ["INCONCLUSIVE", "INCONCLUSIVE"]
    assert "cannot observe trajectory" in d["results"][0]["reason"]


def test_late_spans_are_refused_for_the_scored_trace_only(api, client):
    d = _run(api, client, emit=True)
    scored = d["trace_id"]
    other = secrets.token_hex(16)

    def span(trace_id: str) -> dict:
        return {
            "trace_id": trace_id,
            "span_id": secrets.token_hex(8),
            "name": "late",
            "start_time": "2026-12-09T10:00:00Z",
            "attributes": {},
        }

    headers = {"Authorization": f"Bearer {ADMIN}"}
    r = client.post("/api/v1/traces/ingest", json={"spans": [span(scored), span(other)]}, headers=headers)
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["traces"] == [other] and body["accepted_spans"] == 1
    reason = "belongs to an evaluation that was already scored"
    assert body["refused"] == [{"trace_id": scored, "reason": reason}]
    assert api.get(f"/traces/{other}")["span_count"] == 1
    before = api.get(f"/traces/{scored}")["span_count"]

    alone = client.post("/api/v1/traces/ingest", json={"spans": [span(scored)]}, headers=headers)
    assert alone.status_code == 422
    assert api.get(f"/traces/{scored}")["span_count"] == before
