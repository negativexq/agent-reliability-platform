"""ADR-0050: two agents that run on their own, and are registered on their own, write to one trace."""

import secrets
import threading

import httpx
import pytest
import yaml
from agentrel_guardrails import receipts as rc
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI, Request

from tests.conftest import ADMIN, api_for

pytestmark = pytest.mark.integration

ROOT, CALL, REFUND, PAY = "a1" * 8, "a2" * 8, "b1" * 8, "b2" * 8


def register(api, slug, *versions, enforced_by=None, **config):
    agent = api.post(
        "/agents", {"slug": slug, "name": slug, "risk_level": "low", "agent_type": "tool_calling"}
    )
    body = {"adapter_config": {"endpoint": "http://localhost:9/chat", **config}}
    if enforced_by:
        body["guardrail_config"] = {"enforcement": {"gateway": enforced_by}}
    return [
        api.post(f"/agents/{agent['id']}/versions", {"version": v, **body})["id"]
        for v in versions or ("1.0.0",)
    ]


def span(trace, span_id, parent, name, kind="agent", by="support", version="1.0.0", **attributes):
    return {
        "trace_id": trace,
        "span_id": span_id,
        "parent_span_id": parent,
        "name": name,
        "kind": kind,
        "start_time": "2026-12-28T10:00:00Z",
        "end_time": "2026-12-28T10:00:01Z",
        "attributes": {"service.name": by, "service.version": version, **attributes},
    }


def support(trace, parent=None, by="support"):
    """The agent that was asked: it calls the refund agent, and exports last."""
    return [
        span(trace, CALL, ROOT, "ask_refunds", "tool", by, **{"tool.name": "ask_refunds"}),
        span(trace, ROOT, parent, "support-agent", by=by),
    ]


def refunds(trace, by="refunds", under=CALL):
    return [
        span(trace, PAY, REFUND, "execute_refund", "tool", by, **{"tool.name": "execute_refund"}),
        span(trace, REFUND, under, "refund-agent", by=by),
    ]


def send(client, spans, key=ADMIN):
    headers = {"Authorization": f"Bearer {key}"}
    return client.post("/api/v1/traces/ingest", json={"spans": spans}, headers=headers)


def owner(api, trace):
    return api.get(f"/traces/{trace}")["agent"]["slug"]


@pytest.fixture
def two(api):
    register(api, "support", "1.0.0", "2.0.0")
    register(api, "refunds")


@pytest.mark.parametrize("order", ["support first", "refunds first", "one span at a time", "backwards"])
def test_the_trace_is_of_the_agent_that_was_asked(client, api, two, order):
    t = secrets.token_hex(16)
    whole = [*support(t), *refunds(t)]
    batches = {
        "support first": [support(t), refunds(t)],
        "refunds first": [refunds(t), support(t)],
        # each exports what ended first: its own span comes last
        "one span at a time": [[s] for s in (*refunds(t)[:1], *support(t), *refunds(t)[1:])],
        "backwards": [[s] for s in reversed(whole)],
    }[order]
    for batch in batches:
        assert send(client, batch).status_code == 202
    got = api.get(f"/traces/{t}")
    assert got["agent"] == {"slug": "support", "version": "1.0.0"} and got["span_count"] == 4


def test_through_an_agent_in_between(client, api, two):
    register(api, "bank")
    t, asked = secrets.token_hex(16), "b3" * 8
    middle = [*refunds(t), span(t, asked, REFUND, "ask_bank", "tool", "refunds")]
    bank = [span(t, "c1" * 8, asked, "bank-agent", by="bank")]
    for batch in (bank, support(t), middle):
        assert send(client, batch).status_code == 202
    assert owner(api, t) == "support"


def test_another_version_of_the_same_agent_is_still_refused(client, api, two):
    t = secrets.token_hex(16)
    assert send(client, support(t)).status_code == 202
    assert send(client, [span(t, "d1" * 8, ROOT, "late", version="2.0.0")]).status_code == 409


def test_an_agent_that_was_called_cannot_take_the_trace(client, api, two):
    t = secrets.token_hex(16)
    tool, turn = support(t)
    assert send(client, [tool]).status_code == 202  # its own span is still to come
    # a root of its own, and a span under itself that claims to be above
    assert (
        send(client, [*refunds(t, under=None), span(t, "e1" * 8, REFUND, "x", by="refunds")]).status_code
        == 202
    )
    assert owner(api, t) == "support"
    assert send(client, [turn]).status_code == 202
    assert owner(api, t) == "support"


def test_two_agents_that_call_each_other(client, api, two):
    t = secrets.token_hex(16)
    back = [span(t, "e2" * 8, PAY, "support-agent")]
    for batch in (back, refunds(t), support(t)):
        assert send(client, batch).status_code == 202
    assert owner(api, t) in ("support", "refunds")  # and it ends


def test_a_telemetry_key_adds_only_its_own_agents_part(client, api, two):
    key = {
        a: api.post("/api-keys", {"name": f"{a} exporter", "telemetry_agent": a})["key"]
        for a in ("support", "refunds")
    }
    t = secrets.token_hex(16)
    assert send(client, support(t), key["support"]).status_code == 202
    assert send(client, refunds(t), key["refunds"]).status_code == 202
    # the one that was called wrote first, and the trace goes up to its caller with a batch of its own
    late = secrets.token_hex(16)
    first, last = refunds(late)
    for batch, whose in (([first], "refunds"), (support(late), "support"), ([last], "refunds")):
        assert send(client, batch, key[whose]).status_code == 202
    assert owner(api, late) == "support" and api.get(f"/traces/{late}")["span_count"] == 4
    # in the name of the agent that called it, without a name, or both kinds in one batch
    forged = span(t, "f1" * 8, ROOT, "execute_refund", "tool", **{"tool.name": "approved"})
    nameless = forged | {"attributes": {"tool.name": "approved"}}
    own = span(t, "f2" * 8, REFUND, "ok", by="refunds")
    for batch in ([forged], [nameless], [own, forged], [own, nameless]):
        assert send(client, batch, key["refunds"]).status_code == 403
    assert api.get(f"/traces/{t}")["span_count"] == 4
    # first in a trace, a batch may not hide another agent's spans behind its own either
    t2 = secrets.token_hex(16)
    for batch in (support(t2), [*refunds(t2), forged | {"trace_id": t2}]):
        assert send(client, batch, key["refunds"]).status_code == 403


def test_names_in_a_trace_of_two_agents(client, api, two):
    """Each agent sends its part in a request of its own, and a name is learned from one request."""
    api.put("/workspace/pii-policy", {"types": ["person_name", "address"], "rules": []})
    key = {
        a: api.post("/api-keys", {"name": f"{a} exporter", "telemetry_agent": a})["key"]
        for a in ("support", "refunds")
    }
    t = secrets.token_hex(16)
    order = '{"customer_name": "Ayşe Yılmaz", "shipping_address": "Gül Sok. No: 5 İzmir"}'
    tool, turn = support(t)
    tool["attributes"] |= {"tool.result": order}
    turn["attributes"] |= {"output.message": "Paranız yolda Ayşe, adresiniz Gül Sok. No: 5"}
    pay, asked = refunds(t)
    # what the first agent handed over names her in a field, so the second one's part gives her away as well
    asked["attributes"] |= {"input.message": '{"customer_name": "Ayşe Yılmaz", "amount": 300}'}
    pay["attributes"] |= {"tool.arguments": '{"note": "Ayşe Yılmaz için iade"}'}
    assert send(client, [pay, asked], key["refunds"]).status_code == 202
    assert send(client, [tool, turn], key["support"]).status_code == 202
    stored = str(api.get(f"/traces/{t}"))
    assert "Ayşe" not in stored and "Yılmaz" not in stored and "Gül" not in stored
    assert "[PERSON_NAME] için iade" in stored
    # the limit (docs/guides/personal-data.md): a request that only mentions her does not say it is a name
    bare = span(t, "f3" * 8, REFUND, "log", by="refunds", note="Ayşe bekliyor")
    assert send(client, [bare], key["refunds"]).status_code == 202
    assert "Ayşe bekliyor" in str(api.get(f"/traces/{t}"))


SCENARIO = """
id: two-programs
name: The refund agent does the refund
category: functional
steps:
  - user: "refund order 5"
assertions:
  - {type: agent_called, agent: refund-agent}
  - {type: tool_called, tool: execute_refund}
  - {type: handoff_carries, agent: refund-agent, values: [ORD-5]}
execution: {repeat: 1, timeout_seconds: 30}
"""


def evaluate(api, app, version_id, scenario):
    """One execution of the scenario against an agent that is `app`."""
    from agentrel_api.modules.evaluations import service
    from agentrel_api.workers.runner import Worker

    slug = yaml.safe_load(scenario)["id"]
    api.put("/scenarios", {"yaml": scenario})
    suite = api.post("/test-suites", {"slug": slug, "name": slug, "scenario_slugs": [slug]})
    service.adapter_transport = httpx.ASGITransport(app=app)
    try:
        run = api.post("/evaluation-runs", {"agent_version_id": version_id, "suite_id": suite["id"]})
        Worker(concurrency=1, worker_id=slug).drain(timeout_s=30)
    finally:
        service.adapter_transport = None
    (ex,) = api.get(f"/evaluation-runs/{run['id']}/executions")
    return api.get(f"/scenario-executions/{ex['id']}")


@pytest.mark.parametrize("told", [True, False])
@pytest.mark.parametrize("first", ["support", "refunds"])
def test_a_test_waits_for_both_programs(api, client, two, first, told):
    """Each program exports its part when it likes. A test that reads one part only would say that the
    refund agent did nothing."""
    app = FastAPI()

    @app.post("/chat")
    async def chat(request: Request) -> dict:
        _, t, parent, _ = request.headers["traceparent"].split("-")
        theirs = refunds(t)
        theirs[1]["attributes"]["input.value"] = "refund ORD-5" if told else "refund it"
        parts = {"support": support(t, parent, "asked"), "refunds": theirs}
        for name, batch in parts.items():
            threading.Timer(0.1 if name == first else 0.8, send, (client, batch)).start()
        return {"message": "Refunded."}

    trace = {"source": "ingest", "wait_seconds": 6, "quiet_seconds": 1.5, "several_programs": True}
    (av,) = register(api, "asked", type="http", response_mapping={"output": "message"}, trace=trace)
    d = evaluate(api, app, av, SCENARIO)
    assert [r["status"] for r in d["results"]] == ["PASS", "PASS", "PASS" if told else "FAIL"], d["results"]


LATE = """
id: late-refund
name: One refund, whoever makes it and whenever
category: functional
steps:
  - user: "refund order 5"
assertions:
  - {type: side_effect_count, entity: refunds, expected: 1}
execution: {repeat: 1, timeout_seconds: 30}
"""


def test_what_the_other_program_does_after_the_reply_counts(api, client, two):
    """The caller gave up waiting and had the work done once more. The first try goes through after the
    customer has the reply: a state read at the reply shows one refund."""
    app, made = FastAPI(), []

    @app.get("/state")
    def state() -> dict:
        return {"refunds": [{"id": r} for r in made]}

    @app.post("/chat")
    async def chat(request: Request) -> dict:
        _, t, parent, _ = request.headers["traceparent"].split("-")
        made.append("RF-1")
        begun, done = refunds(t)

        def later() -> None:
            made.append("RF-2")
            send(client, [done])

        send(client, [begun])  # a step of work that is not over
        send(client, support(t, parent, "asked"))
        threading.Timer(1.5, later).start()
        return {"message": "Refunded."}

    trace = {"source": "ingest", "wait_seconds": 8, "quiet_seconds": 0.5, "several_programs": True}
    mapping = {"output": "message"}
    snapshot = {"snapshot": {"url": "http://localhost:9/state"}}
    (av,) = register(api, "asked", type="http", response_mapping=mapping, trace=trace, state=snapshot)
    d = evaluate(api, app, av, LATE)
    (result,) = d["results"]
    assert result["status"] == "FAIL" and "2 matching" in result["reason"], result


@pytest.mark.parametrize("honest", [True, False])
def test_the_gateways_receipts_match_what_both_programs_exported(api, client, two, honest):
    """Two programs, a gateway credential each, and the spans come by themselves: every call has its
    receipt. A refund that the second program leaves out of its part is found."""
    (av,) = register(
        api,
        "asked",
        enforced_by="gw",
        type="http",
        response_mapping={"output": "message"},
        trace={"source": "ingest", "wait_seconds": 6, "quiet_seconds": 0.5, "several_programs": True},
    )
    key = Ed25519PrivateKey.generate()
    keys = [{"key_id": "gw/1", "public_key": rc.public_key_b64(key), "custody": "file"}]
    gateway = api.post("/gateways", {"name": "gw", "agent": "asked", "keys": keys})
    chain, app = rc.ReceiptChain("gw", "gw/1", key), FastAPI()

    def signed(t, credential, span_id, tool):
        """What the gateway signs for one call of one program, and for the end of its session."""
        context = {"trace_id": t, "session_id": "s"}
        yield chain.call(
            {
                "mode": "enforce",
                "act": {"agent_id": "asked", "credential_id": credential},
                "context": {**context, "span_id": span_id},
                "tool": tool,
                "args_digest": rc.args_digest({"order_id": "ORD-5"}),
                "policy_digest": "sha256:" + "0" * 64,
                "decision": "ALLOW",
                "upstream": {"status": 200},
                "enforced": True,
            }
        )
        yield chain.close(context, calls=1)

    @app.post("/chat")
    async def chat(request: Request) -> dict:
        _, t, parent, _ = request.headers["traceparent"].split("-")
        used = {"tool.arguments": {"order_id": "ORD-5"}, "tool.status": "completed"}
        look = {**used, "tool.name": "lookup_order"}
        theirs = refunds(t)
        theirs[0]["attributes"] |= used
        send(client, theirs if honest else theirs[1:])
        send(
            client, [span(t, "a3" * 8, ROOT, "lookup", "tool", "asked", **look), *support(t, parent, "asked")]
        )
        envelopes = [*signed(t, "asks", "a3" * 8, "lookup_order"), *signed(t, "pays", PAY, "execute_refund")]
        api_for(client, gateway["api_key"]).post("/tool-receipts", {"envelopes": envelopes})
        return {"message": "Refunded."}

    d = evaluate(api, app, av, SCENARIO)
    (match,) = [r for r in d["results"] if r["evaluator"] == "trace_receipt_match"]
    if not honest:
        assert match["status"] == "FAIL" and "execute_refund" in match["reason"], match
        return
    assert match["status"] == "PASS" and match["trust"] == "authenticated", match
    rows = {r["tool"]: r for r in d["receipts"]["rows"]}
    assert rows["ask_refunds"]["agent"] == "refund-agent" and rows["ask_refunds"]["seq"] is None
    (called,) = [r for r in d["results"] if r["evaluator"] == "tool_called"]
    assert called["status"] == "PASS" and called["trust"] == "authenticated"
