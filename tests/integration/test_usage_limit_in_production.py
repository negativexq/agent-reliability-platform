"""`usage_limit` where it is used: on production traces that five agents share, written in parts, and on a
test run of an agent that sends its spans with the reply."""

import secrets

import httpx
import pytest
from fastapi import FastAPI, Request

from tests.integration.test_agents_share_a_trace import register, send, span
from tests.integration.test_five_agents_in_one_trace import AGENTS, SHAPES, five, parts  # noqa: F401 - fixture

pytestmark = pytest.mark.integration


def model_call(trace, parent, by, model="known", into=1000, out=200):
    usage = {"gen_ai.usage.input_tokens": into, "gen_ai.usage.output_tokens": out}
    attrs = {"gen_ai.operation.name": "chat", "gen_ai.request.model": model, **usage}
    return span(trace, secrets.token_hex(8), parent, f"chat {model}", "llm", by, **attrs)


@pytest.fixture
def priced(api):
    price = {"model": "known", "input_price_per_mtok": 2, "output_price_per_mtok": 10}  # $0.004 a call
    api.put("/model-prices", price)


def test_five_agents_in_one_trace_are_counted_together(client, api, worker, five, priced, monkeypatch):  # noqa: F811
    from agentrel_api.core.config import get_settings

    monkeypatch.setattr(get_settings(), "online_eval_settle_s", 0)
    limit = {"type": "usage_limit", "max_model_calls": 7, "max_cost_usd": 0.024, "severity": "critical"}
    for agent in ("desk", "bank"):
        api.post("/monitors", {"slug": agent, "name": agent, "agent": agent, "assertions": [limit]})

    def trace(calls_each, odd="known"):
        t = secrets.token_hex(16)
        written = parts(t, SHAPES["a chain"])
        for agent in reversed(AGENTS):  # the one that was asked first ends last
            own = next(s for s in written[agent] if s["kind"] == "agent")["span_id"]
            model = odd if agent == "stock" else "known"
            calls = [model_call(t, own, agent, model) for _ in range(calls_each.get(agent, 1))]
            assert send(client, [*calls, *written[agent]]).status_code == 202
            worker.drain()  # each part is looked at before the next one comes
        return t

    fine = trace({})  # five calls, $0.02
    dear = trace({"desk": 3})  # seven calls, $0.028
    circles = trace({"refunds": 6})
    unknown = trace({}, odd="unpriced")
    both = trace({"desk": 4}, odd="unpriced")  # $0.028 without the one that nobody can price

    seen = {}
    for e in api.get("/monitors/desk/evaluations")["items"]:
        (check,) = e["checks"]
        seen[e["trace_id"]] = (check["status"], check["reason"])
    assert seen[fine] == ("PASS", "5 model calls; $0.02 in cost")
    assert seen[dear] == ("FAIL", "$0.028 in cost, at most $0.024 allowed")
    assert seen[circles][0] == "FAIL" and "10 model calls, at most 7 allowed" in seen[circles][1]
    assert seen[unknown] == ("INCONCLUSIVE", "no price or no tokens for unpriced")
    assert seen[both][0] == "FAIL" and "8 model calls" in seen[both][1] and "$0.028" in seen[both][1]
    # it is the trace of the agent that was asked: the last in the chain gets no finding for it
    found = api.get("/findings", params={"status": "live"})["items"]
    assert [(f["agent"]["slug"], f["severity"]) for f in found] == [("desk", "critical")]
    assert found[0]["occurrences"] == 3
    assert api.get("/monitors/bank")["stats"]["evaluated"] == 0


@pytest.mark.parametrize(("calls", "verdict"), [(2, "PASS"), (3, "FAIL")])
def test_an_agent_that_sends_its_spans_with_the_reply(
    client, api, worker, priced, monkeypatch, calls, verdict
):
    from agentrel_api.modules.evaluations import service

    app = FastAPI()

    @app.post("/chat")
    async def chat(request: Request) -> dict:
        trace = request.headers["traceparent"].split("-")[1]
        spans = [model_call(trace, None, "shop") for _ in range(calls)]
        return {"message": "done", "spans": spans}

    (version,) = register(api, "shop", response_mapping={"output": "message", "spans": "spans"})
    scenario = """
id: limited
name: One answer
category: functional
steps: [{user: "hi"}]
assertions: [{type: usage_limit, max_cost_usd: 0.008}]
"""
    api.put("/scenarios", {"yaml": scenario})
    suite = api.post("/test-suites", {"slug": "limits", "name": "Limits", "scenario_slugs": ["limited"]})
    monkeypatch.setattr(service, "adapter_transport", httpx.ASGITransport(app=app))
    run = api.post("/evaluation-runs", {"agent_version_id": version, "suite_id": suite["id"]})
    worker.drain()
    (execution,) = api.get(f"/evaluation-runs/{run['id']}/executions")
    (result,) = api.get(f"/scenario-executions/{execution['id']}")["results"]
    assert result["status"] == verdict, result["reason"]
    # scored again from what is stored, the price is still known
    again = api.post(f"/evaluation-runs/{run['id']}/rescore", {"source": "recorded"})
    assert (again["rescored"], again["changed"], again["carried_over"]) == (1, 0, {}), again
