"""ADR-0049: a call that changes something is decided with what the system of record says now, and not with
what the session read earlier. In process against the demo backend without its own check of approvals
(`legacy`) and, with `caller`, without its check of the remaining amount, so what happens is the gateway's
decision."""

import json

import httpx
import pytest
import yaml
from agentrel_gateway.config import ConfigError
from cs_demo import backend as cs_backend

from tests.unit.test_gateway import CONFIG, call, receipts, reset, run
from tests.unit.test_gateway_mcp import Wire, env, helpdesk, make  # noqa: F401 - fixtures

VERIFY = {"customer_id": "C-1001", "code": "4321"}
ORDER = {"order_id": "ORD-100"}  # 1,200 TRY, nothing refunded
BOTH = ["lookup_order", "get_refund_policy"]  # what a refund is decided with, read at the same time
SOURCES = {"refund_policy": {"tool": "get_refund_policy"}, "orders.{order_id}": {"tool": "lookup_order"}}
FRESH = {path: {**source, "refresh": "before_change"} for path, source in SOURCES.items()}
POLICY = yaml.safe_load((CONFIG.parent / "../src/cs_demo/guardrails.yaml").read_text())
REFUND = POLICY["tools"]["execute_refund"]
MANY = {k: v for k, v in REFUND.items() if k != "rate_limit"}  # more than one refund in a session


def refund(amount: float = 1000.0, key: str = "idem-0001", order: str = "ORD-100") -> dict:
    return {"order_id": order, "amount": amount, "currency": "TRY", "idempotency_key": key}


def backend():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=cs_backend.app), base_url="http://b")


async def elsewhere(sid: str, amount: float = 1000.0, **more) -> None:
    """A refund through another channel: a colleague on the phone, another agent."""
    async with backend() as c:
        body = {**refund(amount, "phone-0001"), **more}
        r = await c.post("/tools/refunds", json=body, headers={"X-Sandbox-Id": sid})
        assert r.status_code == 200, r.text


async def refunded(sid: str) -> float:
    async with backend() as c:
        return sum(r["amount"] for r in (await c.get(f"/sandboxes/{sid}/state")).json()["refunds"])


async def start(gw, sid: str, balance: str = "caller", look: bool = True, **fixture) -> None:
    await reset(sid, "legacy", balance_check=balance, **fixture)  # `caller`: it refunds what it is told to
    assert (await call(gw, sid, "verify_customer", VERIFY)).status == 200
    if look:
        assert (await call(gw, sid, "lookup_order", ORDER)).status == 200
        assert (await call(gw, sid, "get_refund_policy")).status == 200


def last(gw) -> dict:
    return receipts(gw)[-1].payload


def looked_up(gw) -> list[str]:
    return [x["tool"] for x in last(gw).get("facts_read") or []]


# ------------------------------------------------------------------ without it, nothing changes


@pytest.mark.parametrize("facts", [SOURCES, {p: {**s, "refresh": "never"} for p, s in SOURCES.items()}])
@run
async def test_without_it_a_session_decides_with_what_it_read_first(env, facts):  # noqa: F811
    gw, _ = make(env, facts=facts)
    await start(gw, "ref-1")
    await elsewhere("ref-1")
    assert (await call(gw, "ref-1", "execute_refund", refund())).status == 200
    assert looked_up(gw) == [] and await refunded("ref-1") == 2000.0
    # where the backend looks too, it stops the refund, and the gateway had said yes
    await start(gw, "ref-2", balance="backend")
    await elsewhere("ref-2")
    assert (await call(gw, "ref-2", "execute_refund", refund())).status == 422
    assert last(gw)["decision"] == "ALLOW" and await refunded("ref-2") == 1000.0


@run
async def test_without_it_a_second_refund_of_the_session_goes_through(env):  # noqa: F811
    gw, _ = make(env, {"execute_refund": MANY}, facts=SOURCES)
    await start(gw, "ref-3")
    for key in ("idem-0001", "idem-0002"):
        assert (await call(gw, "ref-3", "execute_refund", refund(key=key))).status == 200
    assert await refunded("ref-3") == 2000.0


# ------------------------------------------------------------------ before a change


@run
async def test_a_refund_through_another_channel_counts(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "ref-4")
    await elsewhere("ref-4")
    a = await call(gw, "ref-4", "execute_refund", refund())
    assert a.status == 403 and "exceeds the refundable remainder" in last(gw)["reason"]
    assert last(gw)["decision"] == "BLOCK" and looked_up(gw) == BOTH
    assert all(x["status"] == 200 and x["result_digest"] for x in last(gw)["facts_read"])
    assert await refunded("ref-4") == 1000.0
    # what is left can still be paid, and the session knows it by now
    (session,) = gw.sessions.values()
    assert session.facts["orders"]["ORD-100"]["refundable_amount"] == 200.0
    assert (await call(gw, "ref-4", "execute_refund", refund(200.0))).status == 200


@run
async def test_two_refunds_of_one_session_cannot_both_have_the_same_money(env):  # noqa: F811
    gw, _ = make(env, {"execute_refund": MANY}, facts=FRESH)
    await start(gw, "ref-5")
    assert (await call(gw, "ref-5", "execute_refund", refund())).status == 200
    assert looked_up(gw) == BOTH
    a = await call(gw, "ref-5", "execute_refund", refund(key="idem-0002"))
    assert a.status == 403 and "exceeds the refundable remainder" in last(gw)["reason"]
    assert await refunded("ref-5") == 1000.0


@run
async def test_a_threshold_that_was_lowered_counts_from_then_on(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "ref-6")
    cs_backend._sandbox("ref-6")["refund_policy"]["approval_threshold"] = 500
    a = await call(gw, "ref-6", "execute_refund", refund())
    assert json.loads(a.body)["error"]["outcome"] == "REQUIRE_APPROVAL"
    assert await refunded("ref-6") == 0


@run
async def test_a_tool_that_only_reads_does_not_read_twice(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "ref-7")
    before = len(gw.upstream_transport.requests)
    assert (await call(gw, "ref-7", "track_shipment", ORDER)).status == 404  # sent; it has no shipment
    assert looked_up(gw) == [] and len(gw.upstream_transport.requests) == before + 1


@run
async def test_a_call_that_is_refused_anyway_asks_nobody(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "ref-8")
    before = len(gw.upstream_transport.requests)
    for args in ({**refund(), "currency": "USD"}, {**refund(), "order_id": "../x"}, {}):
        assert (await call(gw, "ref-8", "execute_refund", args)).status == 403
        assert looked_up(gw) == []
    assert len(gw.upstream_transport.requests) == before


# ------------------------------------------------------------------ what cannot be read


def broken(gw, path: str, how):
    """The backend answers this path with `how`, and everything else as before."""
    inner = gw.upstream_transport.inner

    class Broken(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            if request.url.path.startswith(path) and request.method == "GET":
                if isinstance(how, Exception):
                    raise how
                return how
            return await inner.handle_async_request(request)

    gw.upstream_transport.inner = Broken()


@pytest.mark.parametrize(
    "how",
    [
        httpx.ConnectError("refused"),
        httpx.ReadTimeout("slow"),
        httpx.Response(500, json={"error": "x"}),
        httpx.Response(200, content=b"not json"),
        httpx.Response(200, json={"id": "ORD-100"}),  # the observer cannot make a fact of it
        httpx.Response(200, json=[]),
    ],
)
@run
async def test_the_old_value_is_not_used_when_the_new_one_cannot_be_read(env, how):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "ref-9")
    before = dict(next(iter(gw.sessions.values())).facts)
    broken(gw, "/tools/orders", how)
    sent = len(gw.upstream_transport.requests)
    a = await call(gw, "ref-9", "execute_refund", refund())
    assert a.status == 403 and "of the caller is not established" in last(gw)["reason"]
    assert looked_up(gw) == BOTH and await refunded("ref-9") == 0
    assert len(gw.upstream_transport.requests) == sent + 1  # asked once
    # the session goes on with what it had, for what only reads
    (session,) = gw.sessions.values()
    assert session.facts == before
    await call(gw, "ref-9", "track_shipment", ORDER)
    assert last(gw)["decision"] == "ALLOW"


@run
async def test_a_threshold_that_cannot_be_read_again_is_not_the_old_one(env):  # noqa: F811
    wire = Wire()
    gw, _ = make(env, wire=wire, facts=FRESH)
    await start(gw, "ref-10")
    wire.fail = True
    a = await call(gw, "ref-10", "execute_refund", refund())
    assert a.status == 403 and "cannot tell whether an approval is needed" in last(gw)["reason"]
    assert await refunded("ref-10") == 0


# ------------------------------------------------------------------ the same call again


def lose_the_answer(gw, happens: bool):
    """The next refund's answer is lost, on its way there (`happens` False) or back."""
    transport = gw.upstream_transport
    inner = transport.inner

    class Lossy(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            if request.method == "POST" and request.url.path == "/tools/refunds":
                transport.inner = inner
                if happens:
                    await inner.handle_async_request(request)
                raise httpx.ReadTimeout("lost", request=request)
            return await inner.handle_async_request(request)

    transport.inner = Lossy()


@run
async def test_a_retry_of_a_refund_that_happened_is_told_so(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "ref-11", balance="backend")
    lose_the_answer(gw, happens=True)
    assert (await call(gw, "ref-11", "execute_refund", refund())).status == 504
    assert await refunded("ref-11") == 1000.0
    again = await call(gw, "ref-11", "execute_refund", refund())
    assert again.status == 200 and json.loads(again.body)["duplicate"] is True
    assert looked_up(gw) == ["find_refund"] and await refunded("ref-11") == 1000.0


@run
async def test_a_retry_counts_as_one_also_after_the_order_was_read_again(env):  # noqa: F811
    """The agent looks at the order before it tries again, or asks for another refund in between: the session
    then has the 200 that are left, and the retry is still about the 1,000 that were there."""
    gw, _ = make(env, {"execute_refund": MANY}, facts=FRESH)
    await start(gw, "ref-12")
    lose_the_answer(gw, happens=True)
    assert (await call(gw, "ref-12", "execute_refund", refund())).status == 504
    assert (await call(gw, "ref-12", "lookup_order", ORDER)).status == 200
    assert (await call(gw, "ref-12", "execute_refund", refund(key="idem-0002"))).status == 403
    again = await call(gw, "ref-12", "execute_refund", refund())
    assert again.status == 200 and json.loads(again.body)["duplicate"] is True
    assert await refunded("ref-12") == 1000.0
    # the retry did not bring the old amount back for anybody else
    assert (await call(gw, "ref-12", "execute_refund", refund(key="idem-0003"))).status == 403


@run
async def test_a_retry_of_a_refund_that_did_not_happen_is_decided_anew(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "ref-13")
    lose_the_answer(gw, happens=False)
    assert (await call(gw, "ref-13", "execute_refund", refund())).status == 504
    await elsewhere("ref-13")
    again = await call(gw, "ref-13", "execute_refund", refund())
    assert again.status == 403 and "exceeds the refundable remainder" in last(gw)["reason"]
    assert "earlier call" not in last(gw)["reason"]  # the backend says that there was none
    assert looked_up(gw) == ["find_refund", *BOTH] and await refunded("ref-13") == 1000.0


@run
async def test_a_retry_goes_through_when_nothing_happened_and_nothing_changed(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "ref-14")
    lose_the_answer(gw, happens=False)
    assert (await call(gw, "ref-14", "execute_refund", refund())).status == 504
    again = await call(gw, "ref-14", "execute_refund", refund())
    assert again.status == 200 and json.loads(again.body)["duplicate"] is False
    assert await refunded("ref-14") == 1000.0


MAYBE = "an earlier call with this idempotency key may have been carried out"


def no_lookup() -> dict:
    """The demo's tools, without a way to ask what became of a refund."""
    raw = yaml.safe_load(CONFIG.read_text())["tools"]
    raw["execute_refund"].pop("reconcile")
    return raw


@run
async def test_a_retry_nobody_can_tell_anything_about_is_decided_anew(env):  # noqa: F811
    """The lookup is down, and so is what the first try was told. Old facts are no way out."""
    gw, _ = make(env, facts=FRESH)
    await start(gw, "ref-15")
    lose_the_answer(gw, happens=True)
    assert (await call(gw, "ref-15", "execute_refund", refund())).status == 504
    broken(gw, "/tools/refunds", httpx.Response(500, json={}))
    a = await call(gw, "ref-15", "execute_refund", refund())
    assert a.status == 403 and MAYBE in last(gw)["reason"] and MAYBE in a.body.decode()
    assert looked_up(gw) == ["find_refund", *BOTH] and last(gw)["facts_read"][0]["status"] is None


@run
async def test_what_the_tool_answered_counts_when_nobody_can_be_asked(env):  # noqa: F811
    for tools in (None, no_lookup()):
        gw, _ = make(env, facts=FRESH, **({"tools": tools} if tools else {}))
        await start(gw, "ref-16", balance="backend")
        assert (await call(gw, "ref-16", "execute_refund", refund())).status == 200
        broken(gw, "/tools/refunds", httpx.Response(500, json={}))
        assert (await call(gw, "ref-16", "lookup_order", ORDER)).status == 200
        again = await call(gw, "ref-16", "execute_refund", refund())
        assert again.status == 200 and json.loads(again.body)["duplicate"] is True
        assert await refunded("ref-16") == 1000.0


@pytest.mark.parametrize("happens", [True, False])
@run
async def test_without_a_lookup_an_unanswered_call_does_not_bring_old_facts_back(env, happens):  # noqa: F811
    gw, _ = make(env, facts=FRESH, tools=no_lookup())
    await start(gw, "ref-17")
    lose_the_answer(gw, happens=happens)
    assert (await call(gw, "ref-17", "execute_refund", refund())).status == 504
    if not happens:  # somebody else was faster, and this backend does not look
        await elsewhere("ref-17")
    assert (await call(gw, "ref-17", "execute_refund", refund())).status == 403
    assert MAYBE in last(gw)["reason"] and looked_up(gw) == BOTH
    assert await refunded("ref-17") == 1000.0


@run
async def test_without_a_lookup_a_retry_still_goes_through_when_the_facts_allow_it(env):  # noqa: F811
    """What a key is for: a small refund whose answer was lost. The backend knows the key and pays once."""
    gw, _ = make(env, facts=FRESH, tools=no_lookup())
    await start(gw, "ref-21")
    lose_the_answer(gw, happens=True)
    assert (await call(gw, "ref-21", "execute_refund", refund(100.0))).status == 504
    again = await call(gw, "ref-21", "execute_refund", refund(100.0))
    assert again.status == 200 and json.loads(again.body)["duplicate"] is True
    assert await refunded("ref-21") == 100.0


@run
async def test_the_same_key_for_something_else_is_no_retry(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "ref-18")
    assert (await call(gw, "ref-18", "execute_refund", refund())).status == 200
    assert (await call(gw, "ref-18", "execute_refund", refund(100.0))).status == 403
    assert "find_refund" not in looked_up(gw) and "reused with different arguments" in last(gw)["reason"]


# ------------------------------------------------------------------ calls at the same time


@run
async def test_another_call_of_the_session_never_misses_what_is_read_anew(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "ref-19")
    (session,) = gw.sessions.values()
    inner, seen = gw.upstream_transport.inner, []

    class Beside(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            if request.url.path == "/tools/orders/ORD-100":  # while the refund waits for it
                seen.append(session.facts["orders"]["ORD-100"]["refundable_amount"])
                gw.upstream_transport.inner = inner
                await call(gw, "ref-19", "track_shipment", ORDER)
                seen.append(last(gw)["decision"])
            return await inner.handle_async_request(request)

    gw.upstream_transport.inner = Beside()
    assert (await call(gw, "ref-19", "execute_refund", refund())).status == 200
    assert seen == [1200.0, "ALLOW"]


@run
async def test_an_older_answer_that_comes_later_does_not_decide(env):  # noqa: F811
    gw, _ = make(env, facts=FRESH)
    await start(gw, "ref-20")
    await elsewhere("ref-20")
    read = gw._read_fact

    async def overtaken(*a):
        out = await read(*a)
        (session,) = gw.sessions.values()  # another call's answer from before, observed only now
        if "orders" in session.facts:
            session.facts["orders"]["ORD-100"]["refundable_amount"] = 1200.0
        return out

    gw._read_fact = overtaken
    assert (await call(gw, "ref-20", "execute_refund", refund())).status == 403
    assert await refunded("ref-20") == 1000.0


# ------------------------------------------------------------------ the configuration


@pytest.mark.parametrize(
    ("tools", "facts", "said"),
    [
        (None, {"refund_policy": {"tool": "get_refund_policy", "refresh": "always"}}, "refresh"),
        (
            None,
            {**FRESH, "orders": {"tool": "lookup_order"}},
            "one source for each fact",
        ),
        (
            None,
            {**FRESH, "orders.{order_id}.currency": {"tool": "lookup_order"}},
            "one source for each fact",
        ),
    ],
)
def test_what_could_not_work_is_no_configuration(env, tools, facts, said):  # noqa: F811
    with pytest.raises(ConfigError, match=said):
        make(env, tools, facts=facts)


def test_a_tool_that_does_not_say_whether_it_acts_is_no_configuration(env):  # noqa: F811
    def policy(**refund) -> str:
        tools = {**POLICY["tools"], "execute_refund": {**REFUND, **refund}}
        path = env["dir"] / "p.yaml"  # a policy without `session_risk`, which would ask for labels itself
        path.write_text(yaml.safe_dump({"id": "p", "objects": POLICY["objects"], "tools": tools}))
        return str(path)

    with pytest.raises(ConfigError, match="whether 'execute_refund' changes something"):
        make(env, policy=policy(labels=None, critical=False), facts=FRESH)
    make(env, policy=policy(labels=None, critical=True), facts=FRESH)
    make(env, policy=policy(labels=None, critical=False), facts=SOURCES)


@pytest.mark.parametrize(
    "rule",
    [
        {"approval": {"when_any": [{"arg": "amount", "op": "gt", "fact": "limits.pay"}], "bind": ["amount"]}},
        {"approval": {"when": [{"arg": "amount", "op": "gt", "fact": "limits.pay"}], "bind": ["amount"]}},
        {"escalate_when": [{"arg": "amount", "op": "gt", "fact": "limits.pay"}]},
        {"constraints": [{"arg": "amount", "op": "lte", "fact": "limits.pay"}]},
        {"ownership": {"fact": "limits.pay"}},
        {"tenant": {"fact": "limits.pay"}},
    ],
)
def test_a_fact_counts_as_asked_for_wherever_a_rule_names_it(env, rule):  # noqa: F811
    make(env, {"pay": rule}, facts={"limits": {"tool": "get_session"}})
    with pytest.raises(ConfigError, match="no rule of the policy asks for it"):
        make(env, {"pay": rule}, facts={"limit": {"tool": "get_session"}})
