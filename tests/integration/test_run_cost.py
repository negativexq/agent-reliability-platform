"""What an agent costs per execution, from the token usage in its traces and the workspace's
model prices, and the `cost_per_run_usd` rule that reads it (unknown is never zero)."""

import secrets
import threading
import time

import httpx
import pytest
from fastapi import FastAPI, Request

from tests.conftest import ADMIN

pytestmark = pytest.mark.integration

SCENARIO = """
id: costed-answer
name: An answer that used a model
category: functional
steps:
  - user: "what is my order status"
assertions:
  - {type: output_contains, text: "shipped"}
  - {type: usage_limit, max_model_calls: 1, max_cost_usd: 0.0039, required: false}
execution: {repeat: 2, timeout_seconds: 30}
"""


def _agent(client, model: str) -> FastAPI:
    """Answers, then exports one LLM span with token usage into the trace it was called with."""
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
                "name": f"chat {model}",
                "start_time": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now)) + "Z",
                "end_time": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now + 1)) + "Z",
                "attributes": {
                    "gen_ai.operation.name": "chat",
                    "gen_ai.request.model": model,
                    "gen_ai.usage.input_tokens": 1000,
                    "gen_ai.usage.output_tokens": 200,
                },
            }
            r = client.post(
                "/api/v1/traces/ingest", json={"spans": [span]}, headers={"Authorization": f"Bearer {ADMIN}"}
            )
            assert r.status_code == 202, r.text

        threading.Timer(0.2, export).start()
        return {"message": "Your order has shipped."}

    return app


def _run(api, client, model: str = "agent-model-1") -> dict:
    from agentrel_api.modules.evaluations import service
    from agentrel_api.workers.runner import Worker

    service.adapter_transport = httpx.ASGITransport(app=_agent(client, model))
    try:
        agent = api.post(
            "/agents",
            {"slug": "costed", "name": "Costed", "risk_level": "low", "agent_type": "conversational"},
        )
        api.put("/scenarios", {"yaml": SCENARIO})
        suite = api.post("/test-suites", {"slug": "cost", "name": "c", "scenario_slugs": ["costed-answer"]})
        av = api.post(
            f"/agents/{agent['id']}/versions",
            {
                "version": "1.0.0",
                "adapter_config": {
                    "type": "http",
                    "endpoint": "http://localhost:9/chat",
                    "response_mapping": {"output": "message"},
                    "trace": {"source": "ingest", "wait_seconds": 3, "quiet_seconds": 0.5},
                },
            },
        )
        run = api.post("/evaluation-runs", {"agent_version_id": av["id"], "suite_id": suite["id"]})
        Worker(concurrency=1, worker_id="costed").drain(timeout_s=30)
    finally:
        service.adapter_transport = None
    return api.get(f"/evaluation-runs/{run['id']}")


def _limit(api, run: dict) -> tuple[str, str]:
    seen = set()
    for e in api.get(f"/evaluation-runs/{run['id']}/executions"):
        full = api.get(f"/scenario-executions/{e['id']}")
        seen |= {(x["status"], x["reason"]) for x in full["results"] if x["evaluator"] == "usage_limit"}
    (one,) = seen
    return one


def _cost_rule(api, run_id: str, limit: float) -> dict:
    policy = f"id: c\nname: c\nrisk_level: low\nperformance:\n  cost_per_run_usd: {{max: {limit}}}\n"
    sim = api.post("/policies/simulate", {"yaml": policy, "evaluation_run_ids": [run_id]})
    return next(r for r in sim["rule_results"] if r["rule"] == "cost_per_run_usd")


def test_a_model_without_a_price_leaves_the_cost_unknown_and_says_which(api, client):
    run = _run(api, client)
    cost = run["summary"]["cost"]
    assert cost["executions"] == 2 and cost["priced"] == 0 and not cost["complete"]
    assert cost["input_tokens"] == 2000 and cost["output_tokens"] == 400  # usage is known
    assert cost["unpriced"]["models_without_price"] == ["agent-model-1"]
    rule = _cost_rule(api, run["id"], 0.01)
    assert rule["status"] == "INCONCLUSIVE"
    assert "2 of 2 executions have no cost" in rule["explanation"]
    assert "no price for agent-model-1 (set it under Model prices)" in rule["explanation"]
    assert _limit(api, run) == ("INCONCLUSIVE", "no price or no tokens for agent-model-1")


def test_a_priced_model_gives_the_cost_per_execution_the_gate_reads(api, client):
    price = client.put(
        "/api/v1/model-prices",
        json={"model": "agent-model-1", "input_price_per_mtok": 2, "output_price_per_mtok": 10},
        headers={"Authorization": f"Bearer {ADMIN}"},
    )
    assert price.status_code == 200, price.text
    run = _run(api, client)
    cost = run["summary"]["cost"]
    each = (1000 * 2 + 200 * 10) / 1_000_000  # $0.004
    assert cost["complete"] and cost["priced"] == 2
    assert cost["per_execution"]["mean"] == pytest.approx(each)
    assert cost["total_usd"] == pytest.approx(2 * each)
    assert cost["models"] == ["agent-model-1"]

    ok = _cost_rule(api, run["id"], 0.01)
    assert ok["status"] == "PASS" and ok["actual"] == pytest.approx(each)
    assert "$0.0040 per execution on average over 2" in ok["explanation"]
    assert _cost_rule(api, run["id"], 0.001)["status"] == "FAIL"
    # the check of the scenario reads the same: $0.004 is over $0.0039
    assert _limit(api, run) == ("FAIL", "$0.004 in cost, at most $0.0039 allowed")


def test_dated_snapshots_take_the_base_models_price_and_prices_are_audited(api, client):
    headers = {"Authorization": f"Bearer {ADMIN}"}
    client.put(
        "/api/v1/model-prices",
        json={"model": "agent-model", "input_price_per_mtok": 1, "output_price_per_mtok": 1},
        headers=headers,
    )
    run = _run(api, client, model="agent-model-2026-12-01")
    assert run["summary"]["cost"]["per_execution"]["mean"] == pytest.approx(1200 / 1_000_000)
    listed = api.get("/model-prices")
    assert [(p["model"], p["source"]) for p in listed] == [("agent-model", "price_list")]
    event = api.get("/audit-events?action=model_price.set")["items"][0]
    assert event["data"].items() >= {"model": "agent-model", "before": None, "after": [1.0, 1.0]}.items()


def test_only_admins_set_prices(reviewer_api, client):
    from tests.conftest import REVIEWER

    r = client.put(
        "/api/v1/model-prices",
        json={"model": "x", "input_price_per_mtok": 1, "output_price_per_mtok": 1},
        headers={"Authorization": f"Bearer {REVIEWER}"},
    )
    assert r.status_code == 403
    assert reviewer_api.get("/model-prices") == []
