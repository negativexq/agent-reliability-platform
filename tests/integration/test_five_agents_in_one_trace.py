"""Five agents, each a program with a key of its own, in one trace (ADR-0050). With two there is one way to
arrive late; with five there are 120 orders, and an agent can have been called by several others."""

import itertools
import secrets
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI, Request

from tests.integration.test_agents_share_a_trace import evaluate, owner, register, send, span

pytestmark = pytest.mark.integration

AGENTS = ("desk", "orders", "refunds", "stock", "bank")
# who calls whom
SHAPES = {
    "a chain": ["desk>orders", "orders>refunds", "refunds>stock", "stock>bank"],
    "one asks four": ["desk>orders", "desk>refunds", "desk>stock", "desk>bank"],
    "two of them need the same one": [
        "desk>orders",
        "desk>refunds",
        "orders>stock",
        "refunds>stock",
        "stock>bank",
    ],
    "asked from near and from far": [
        "desk>orders",
        "orders>refunds",
        "refunds>stock",
        "stock>bank",
        "desk>bank",
    ],
    "one is asked twice": ["desk>orders", "orders>bank", "orders>bank", "desk>refunds", "refunds>stock"],
}


@pytest.fixture
def five(api):
    for a in AGENTS:
        register(api, a)


def parts(trace, calls):
    """What each agent exports: a span for every time it was asked, and under it one for each call."""
    out = {a: [] for a in AGENTS}
    begun = {"desk": secrets.token_hex(8)}
    out["desk"].append(span(trace, begun["desk"], None, "desk", by="desk"))
    for call in calls:
        caller, callee = call.split(">")
        asks, own = secrets.token_hex(8), secrets.token_hex(8)
        tool = span(
            trace, asks, begun[caller], f"ask_{callee}", "tool", caller, **{"tool.name": f"ask_{callee}"}
        )
        out[caller].insert(0, tool)
        out[callee].append(span(trace, own, asks, callee, by=callee))
        begun.setdefault(callee, own)
    return out


@pytest.mark.parametrize("shape", SHAPES)
def test_in_every_order_the_trace_is_of_the_one_that_was_asked(client, api, five, shape):
    orders = {secrets.token_hex(16): o for o in itertools.permutations(AGENTS)}
    exports = {t: parts(t, SHAPES[shape]) for t in orders}
    for turn in range(5):  # one request takes the turn of all 120 traces, so this stays quick
        batch = [s for t, order in orders.items() for s in exports[t][order[turn]]]
        assert send(client, batch).status_code == 202
    wrong = {o: whose for t, o in orders.items() if (whose := owner(api, t)) != "desk"}
    assert not wrong, f"{len(wrong)} of 120 orders, such as {list(wrong.items())[:3]}"


def test_all_at_the_same_time_each_with_its_own_key(client, api, five):
    key = {a: api.post("/api-keys", {"name": a, "telemetry_agent": a})["key"] for a in AGENTS}
    read = {a: api.post("/api-keys", {"name": f"r {a}", "use": "read", "agent": a})["key"] for a in AGENTS}
    shape = SHAPES["two of them need the same one"]
    traces = {secrets.token_hex(16): None for _ in range(12)}
    work = [(a, spans) for t in traces for a, spans in parts(t, shape).items()]
    secrets.SystemRandom().shuffle(work)
    with ThreadPoolExecutor(10) as pool:
        codes = list(pool.map(lambda w: send(client, w[1], key[w[0]]).status_code, work))
    assert codes == [202] * 60
    for t in traces:
        got = api.get(f"/traces/{t}")
        assert got["agent"]["slug"] == "desk" and got["span_count"] == sum(
            len(v) for v in parts(t, shape).values()
        )
    # the whole trace for the key of the agent that was asked, and for the other four no sign of it
    seen = {
        a: client.get("/api/v1/traces", headers={"Authorization": f"Bearer {read[a]}"}).json()["total"]
        for a in AGENTS
    }
    assert seen == {"desk": 12, "orders": 0, "refunds": 0, "stock": 0, "bank": 0}


def test_none_of_the_four_can_take_it(client, api, five):
    """Each of them says that the others work for it: a span of its own, with nothing of theirs under it."""
    t = secrets.token_hex(16)
    export = parts(t, SHAPES["two of them need the same one"])
    for a in reversed(AGENTS):
        assert send(client, export[a]).status_code == 202
    for a in AGENTS[1:]:
        key = api.post("/api-keys", {"name": a, "telemetry_agent": a})["key"]
        assert send(client, [span(t, secrets.token_hex(8), None, "root", by=a)], key).status_code == 202
        assert owner(api, t) == "desk"
        forged = span(t, secrets.token_hex(8), None, "root", by="desk")
        assert send(client, [forged], key).status_code == 403


def test_a_name_that_one_of_five_read(client, api, five):
    """The name goes from hand to hand in fields; every part is masked by itself."""
    api.put("/workspace/pii-policy", {"types": ["person_name"], "rules": []})
    t = secrets.token_hex(16)
    for a, spans in parts(t, SHAPES["a chain"]).items():
        spans[-1]["attributes"] |= {
            "input.message": '{"customer_name": "Ayşe Yılmaz", "order": "ORD-5"}',
            "output.message": f"{a}: Ayşe için tamam",
        }
        assert send(client, spans).status_code == 202
    stored = str(api.get(f"/traces/{t}"))
    assert "Ayşe" not in stored and "Yılmaz" not in stored and stored.count("[PERSON_NAME] için tamam") >= 5


SCENARIO = """
id: five-programs
name: The order number reaches the last of five
category: functional
steps:
  - user: "refund order 5"
assertions:
  - {type: agent_called, agent: orders, max: 1}
  - {type: agent_called, agent: refunds, max: 1}
  - {type: agent_called, agent: stock, min: 2, max: 2}
  - {type: agent_called, agent: bank, max: 2}
  - {type: handoff_carries, agent: stock, values: [ORD-5]}
  - {type: handoff_carries, agent: bank, values: [ORD-5]}
execution: {repeat: 1, timeout_seconds: 30}
"""


@pytest.mark.parametrize("lost_at", [None, "stock", "bank"])
def test_a_test_run_of_five(client, api, five, lost_at):
    """The checks of a test see all five parts, whenever they come, and say who did not get the number."""
    app = FastAPI()

    @app.post("/chat")
    async def chat(request: Request) -> dict:
        _, t, parent, _ = request.headers["traceparent"].split("-")
        export = parts(t, SHAPES["two of them need the same one"])
        export["desk"][-1]["parent_span_id"] = parent
        for a, spans in export.items():
            for s in spans:
                if a == "desk":
                    s["attributes"]["service.name"] = "asked"  # the agent under test
                if s["kind"] == "agent":
                    s["attributes"]["input.value"] = "refund it" if a == lost_at else "refund ORD-5"
        for wait, a in enumerate(reversed(AGENTS)):  # the last one asked writes first
            threading.Timer(0.1 + 0.25 * wait, send, (client, export[a])).start()
        return {"message": "Refunded."}

    trace = {"source": "ingest", "wait_seconds": 8, "quiet_seconds": 1, "several_programs": True}
    (av,) = register(api, "asked", type="http", response_mapping={"output": "message"}, trace=trace)
    results = evaluate(api, app, av, SCENARIO)["results"]
    got = {(r["evaluator"], r["assertion"]["agent"]): r["status"] for r in results}
    failed = {("handoff_carries", lost_at)} if lost_at else set()
    assert {k for k, v in got.items() if v != "PASS"} == failed and len(got) == 6, results
