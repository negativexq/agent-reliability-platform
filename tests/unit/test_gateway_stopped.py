"""ADR-0056: a person stopped the agent, and the gateway refuses every call until it is let go on. The
platform here answers what a test tells it to."""

import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from agentrel_gateway.app import create_app
from agentrel_gateway.config import ConfigError
from agentrel_gateway.service import AGENT_STOPPED
from agentrel_gateway.stopped import FILE
from agentrel_guardrails import receipts as rc

from tests.support.waits import soon
from tests.unit.test_gateway import (  # noqa: F401 - env is a fixture
    AUTH,
    _pub,
    call,
    chain_ok,
    env,
    receipts,
    reset,
    run,
    verify_and_refund,
)
from tests.unit.test_gateway import make as make_gateway

AT = "2026-12-29T20:00:00Z"
WHY = "somebody saw refunds nobody asked for"


class Platform(httpx.AsyncBaseTransport):
    """Answers what `says` holds: a stop's id, None, or a response / an error of its own."""

    def __init__(self) -> None:
        self.says: object = None
        self.asked = 0
        self.envelopes: list[dict] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer gateway-key"
        if request.url.path == "/api/v1/tool-receipts":
            sent = json.loads(await request.aread())["envelopes"]
            self.envelopes += sent
            return httpx.Response(200, json={"results": [{"status": "accepted"} for _ in sent]})
        assert (request.method, request.url.path) == ("GET", "/api/v1/gateway/stop")
        self.asked += 1
        if isinstance(self.says, Exception):
            raise self.says
        if isinstance(self.says, httpx.Response):
            return self.says
        stop = {"id": str(self.says), "at": AT, "reason": WHY} if self.says else None
        return httpx.Response(200, json={"stopped": stop})


def make(env, **over):  # noqa: F811
    gw, backend = make_gateway(env, **over)
    platform = Platform()
    connect(gw, platform)
    return gw, backend, platform


def connect(gw, platform) -> None:
    gw.config = gw.config.model_copy(
        update={
            "platform": type(gw.config)
            .model_fields["platform"]
            .annotation.__args__[0](url="http://platform", api_key="env:X")
        }
    )
    gw.platform_key, gw.platform_transport = "gateway-key", platform


async def stop(gw, platform):
    platform.says = uuid4()
    await gw.watch_stop()
    return str(platform.says)


async def go_on(gw, platform):
    platform.says = None
    await gw.watch_stop()


def refused(ans) -> bool:
    return ans.status == 403 and json.loads(ans.body)["error"]["rule"] == AGENT_STOPPED


def held(gw) -> list:
    """What each checkpoint in the spool says about the stop."""
    key = {"cs-gateway/1": _pub(gw)}
    return [
        rc.open_envelope(r.envelope, key).payload.get("stopped")
        for r in gw.spool.pending(10_000)[0]
        if r.kind == "checkpoint"
    ]


@pytest.mark.parametrize("mode", ["enforce", "log_only"])
@run
async def test_no_call_goes_out_until_the_agent_is_let_go_on(env, mode, monkeypatch):  # noqa: F811
    gw, backend, platform = make(env, mode=mode)
    await reset("st-1")
    assert (
        await call(gw, "st-1", "verify_customer", {"customer_id": "C-1001", "code": "4321"})
    ).status == 200
    await stop(gw, platform)
    before = len(backend.requests)
    sent: list = []
    monkeypatch.setattr(gw.intents, "open", lambda *a: sent.append(a))

    for tool, args in (
        ("lookup_order", {"order_id": "ORD-100"}),
        (
            "execute_refund",
            {"order_id": "ORD-100", "amount": 1, "currency": "TRY", "idempotency_key": "k-000001"},
        ),
        ("search_knowledge_base", {"query": "iade"}),  # over MCP
        ("no_such_tool", {}),
    ):
        ans = await call(gw, "st-1", tool, args)
        assert refused(ans), ans.body
        assert WHY not in ans.body.decode()  # the agent would repeat it to a customer
        last = receipts(gw)[-1].payload
        assert last["decision"] == "BLOCK" and last["reason"].startswith("agent_stopped: ")
        assert last["tool"] == tool and last["upstream"]["status"] is None and last["token_nonce"] is None
        assert ans.headers["x-agentrel-receipt"] == last["receipt_id"]
    assert len(backend.requests) == before
    assert sent == []  # decided, and not only caught at the last look
    chain_ok(gw)

    monkeypatch.undo()
    await go_on(gw, platform)  # the session is as it was: the customer is still known
    assert (await call(gw, "st-1", "lookup_order", {"order_id": "ORD-100"})).status == 200


@run
async def test_a_stopped_call_uses_nothing_up(env):  # noqa: F811
    """The refund the agent tried while it was stopped is not the one its session may make."""
    gw, _, platform = make(env)
    await reset("st-2")
    await stop(gw, platform)
    args = {"order_id": "ORD-100", "amount": 100.0, "currency": "TRY", "idempotency_key": "idem-0001"}
    assert refused(await call(gw, "st-2", "execute_refund", args))
    await go_on(gw, platform)
    ans = await verify_and_refund(gw, "st-2")
    assert ans.status == 200 and json.loads(ans.body)["status"] == "completed"


SILENT = [
    httpx.ConnectError("down"),
    httpx.ReadTimeout("slow"),
    httpx.Response(500),
    httpx.Response(401, json={"stopped": None}),
    httpx.Response(404),  # a platform from before
    httpx.Response(200, text="<html>sign in</html>"),
    httpx.Response(200, json={}),
    httpx.Response(200, json=None),
    httpx.Response(200, json={"stopped": False}),
    httpx.Response(200, json={"stopped": {"id": "x", "at": AT}}),
    httpx.Response(302, headers={"location": "http://elsewhere/"}, json={"stopped": None}),
]


@pytest.mark.parametrize(
    "answer", SILENT, ids=lambda a: type(a).__name__ + str(getattr(a, "status_code", ""))
)
@run
async def test_what_is_no_answer_changes_nothing(env, answer):  # noqa: F811
    gw, _, platform = make(env)
    await reset("st-3")
    platform.says = answer
    await gw.watch_stop()
    assert (await call(gw, "st-3", "get_session")).status == 200  # it was running and goes on

    await stop(gw, platform)
    platform.says = answer
    await gw.watch_stop()
    assert refused(await call(gw, "st-3", "get_session"))  # it was stopped and stays so


@run
async def test_a_restart_does_not_let_the_agent_go_on(env):  # noqa: F811
    gw, _, platform = make(env)
    await reset("st-4")
    sid = await stop(gw, platform)

    again, backend, platform = make(env)
    platform.says = httpx.ConnectError("down")
    async with again_running(again):
        assert refused(await call(again, "st-4", "get_session"))
        assert held(again)[-1]["stop_id"] == sid  # and it says so with its first checkpoint
        platform.says = None
        await again.watch_stop()
        assert (await call(again, "st-4", "get_session")).status == 200
    assert not (env["dir"] / "spool" / FILE).exists()
    assert (await call(make(env)[0], "st-4", "get_session")).status == 200


def again_running(gw):
    app = create_app(gw)
    return app.router.lifespan_context(app)


@run
async def test_the_gateway_asks_before_it_takes_its_first_call(env):  # noqa: F811
    """Stopped while the gateway was away."""
    gw, _, platform = make(env)
    platform.says = uuid4()
    async with again_running(gw):
        assert platform.asked == 1
        assert refused(await call(gw, "st-5", "get_session"))
        assert held(gw) == [{"stop_id": str(platform.says), "under_way": 0, "open": 0}]


@run
async def test_the_gateway_hears_of_it_by_itself(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr("agentrel_gateway.app.ASK_S", 0.02)
    gw, _, platform = make(env)
    await reset("st-6")
    async with again_running(gw):
        assert (await call(gw, "st-6", "get_session")).status == 200
        platform.says = uuid4()
        await asyncio.sleep(0.2)
        assert refused(await call(gw, "st-6", "get_session"))
        platform.says = None
        await asyncio.sleep(0.2)
        assert (await call(gw, "st-6", "get_session")).status == 200


def test_a_stop_that_cannot_be_read_keeps_the_gateway_from_starting(env):  # noqa: F811
    make(env)
    (env["dir"] / "spool" / FILE).write_text("{")
    with pytest.raises(ConfigError, match="is stopped"):
        make(env)


@run
async def test_a_stop_that_cannot_be_kept_still_holds(env, monkeypatch):  # noqa: F811
    gw, _, platform = make(env)

    def full(*_):
        raise OSError("no space left")

    monkeypatch.setattr("agentrel_gateway.stopped.write_durably", full)
    await stop(gw, platform)
    assert refused(await call(gw, "st-7", "get_session"))


@pytest.mark.parametrize("mode", ["enforce", "log_only"])
@run
async def test_a_call_that_was_allowed_and_has_not_left_does_not_leave(env, monkeypatch, mode):  # noqa: F811
    gw, backend, platform = make(env, mode=mode)
    await reset("st-8")
    write = gw.intents.open

    def slowly(*a):
        write(*a)
        gw.stop.now = held_stop  # it arrives while the call is written to disk

    await stop(gw, platform)
    held_stop = gw.stop.now
    await go_on(gw, platform)
    monkeypatch.setattr(gw.intents, "open", slowly)
    before = len(backend.requests)
    assert refused(await call(gw, "st-8", "get_session"))
    assert len(backend.requests) == before
    assert receipts(gw)[-1].payload["decision"] == "BLOCK"
    assert gw.intents.pending() == [] and not gw.under_way
    chain_ok(gw)


@run
async def test_a_call_that_waits_for_a_fact_does_not_slip_through(env, monkeypatch):  # noqa: F811
    """It was allowed to look the approval up, and the stop came meanwhile."""
    gw, backend, platform = make(env)
    await reset("st-9", approval_policy="approve")
    big = {"order_id": "ORD-200", "amount": 6000.0, "currency": "TRY", "idempotency_key": "idem-0009"}
    await call(gw, "st-9", "verify_customer", {"customer_id": "C-1001", "code": "4321"})
    await call(gw, "st-9", "lookup_order", {"order_id": "ORD-200"})
    await call(gw, "st-9", "get_refund_policy")
    asked = {k: big[k] for k in ("order_id", "amount", "currency")}
    apr = json.loads((await call(gw, "st-9", "request_approval", asked)).body)
    look = gw._approval

    async def meanwhile(*a):
        found = await look(*a)
        await stop(gw, platform)
        return found

    monkeypatch.setattr(gw, "_approval", meanwhile)
    assert refused(await call(gw, "st-9", "execute_refund", {**big, "approval_id": apr["id"]}))
    assert not any(r.url.path == "/tools/refunds" for r in backend.requests)
    assert receipts(gw)[-1].payload["approval_id"] is None

    # it was refused before it was allowed, so the session still has its one refund
    monkeypatch.setattr(gw, "_approval", look)
    await go_on(gw, platform)
    again = {**big, "idempotency_key": "idem-0010", "approval_id": apr["id"]}
    assert (await call(gw, "st-9", "execute_refund", again)).status == 200


@run
async def test_a_call_that_comes_while_stopped_asks_nobody_else(env, monkeypatch):  # noqa: F811
    """Neither who its user is nor what the other gateways saw: whoever answers that may be away, and if the
    agent goes on in between, the call would be decided without its user."""
    gw, _, platform = make(env)
    await reset("st-10")
    await stop(gw, platform)

    async def goes_on(*_):
        gw.stop.now = None

    for name in ("_subject", "_as_pinned", "_seen_by_others"):
        monkeypatch.setattr(gw, name, goes_on)
    for tool in ("get_session", "search_knowledge_base"):
        assert refused(await call(gw, "st-10", tool))
        assert gw.stop.now is not None


@run
async def test_what_was_under_way_is_said_and_then_that_it_is_done(env, monkeypatch):  # noqa: F811
    gw, backend, platform = make(env)
    await reset("st-11")
    arrived, answer = asyncio.Event(), asyncio.Event()
    inner = backend.handle_async_request

    async def slow(request):
        arrived.set()
        await soon(answer.wait())
        return await inner(request)

    monkeypatch.setattr(backend, "handle_async_request", slow)
    under_way = asyncio.create_task(call(gw, "st-11", "get_session"))
    await soon(arrived.wait())
    sid = await stop(gw, platform)
    assert held(gw)[-1] == {"stop_id": sid, "under_way": 1, "open": 0}
    said = len(held(gw))
    await gw.watch_stop()
    assert len(held(gw)) == said  # nothing new, nothing said

    answer.set()
    assert (await under_way).status == 200  # it had left: its answer is signed as always
    assert receipts(gw)[-1].payload["decision"] == "ALLOW"
    await gw.watch_stop()
    assert held(gw)[-1] == {"stop_id": sid, "under_way": 0, "open": 0}
    await go_on(gw, platform)
    assert held(gw)[-1] is None
    said = len(held(gw))
    await gw.watch_stop()
    assert len(held(gw)) == said
    chain_ok(gw)


@run
async def test_calls_whose_outcome_is_open_are_counted(env):  # noqa: F811
    gw, _, platform = make(env)
    gw.unresolved.add(str(uuid4()), {"tool": "execute_refund", "sent_at": 0, "args": {}})
    await stop(gw, platform)
    assert held(gw)[-1]["open"] == 1


@run
async def test_no_call_leaves_after_the_stop_among_many_at_once(env):  # noqa: F811
    gw, backend, platform = make(env)
    await reset("st-12")
    gone: list[bool] = []
    inner = backend.handle_async_request

    async def noted(request):
        gone.append(gw.stop.now is None)
        return await inner(request)

    backend.handle_async_request = noted

    async def one(i):
        await asyncio.sleep(i / 2000)
        return await call(gw, "st-12", "get_session")

    calls = [asyncio.create_task(one(i)) for i in range(60)]
    await asyncio.sleep(0.02)
    await stop(gw, platform)
    answers = await asyncio.gather(*calls)
    assert all(gone) and 0 < len(gone) < 60
    assert [a.status == 200 for a in answers].count(True) == len(gone)
    assert all(a.status == 200 or refused(a) for a in answers)
    assert len(receipts(gw)) == 60
    chain_ok(gw)


@run
async def test_a_newer_stop_takes_the_place_of_the_last_one(env):  # noqa: F811
    gw, _, platform = make(env)
    first = await stop(gw, platform)
    second = await stop(gw, platform)  # let go on and stopped again between two questions
    assert [h["stop_id"] for h in held(gw)] == [first, second]


@run
async def test_the_health_page_says_it_and_stays_healthy(env):  # noqa: F811
    """503 would have the gateway restarted, for something that is meant."""
    gw, _, platform = make(env)
    app = create_app(gw, background=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw") as c:
        assert (await c.get("/health")).json()["agent_stopped"] is None
        await stop(gw, platform)
        r = await c.get("/health")
        assert r.status_code == 200 and r.json()["agent_stopped"].startswith("2026-12-29T20:00:00")
        ans = await c.post("/tools/get_session", json={}, headers={**AUTH, "X-Session-Id": "st-13"})
        assert ans.status_code == 403


@run
async def test_a_gateway_without_a_platform_asks_nobody(env):  # noqa: F811
    gw, _ = make_gateway(env)
    await reset("st-14")
    await gw.watch_stop()
    assert (await call(gw, "st-14", "get_session")).status == 200
    assert held(gw) == []


@run
async def test_the_confirmation_reaches_the_platform(env):  # noqa: F811
    gw, _, platform = make(env)
    sid = await stop(gw, platform)
    await gw.ship()
    (envelope,) = platform.envelopes
    assert rc.open_envelope(envelope, {"cs-gateway/1": _pub(gw)}).payload["stopped"]["stop_id"] == sid
