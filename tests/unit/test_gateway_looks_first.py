"""A tool answered, and its answer does not show the work: the gateway reads the system of record once
before the agent hears anything (ADR-0055). Without that 13 of 20 customers were told "I can't confirm it"."""

import asyncio
import json

import httpx
import pytest
from agentrel_gateway import service
from agentrel_gateway.config import ConfigError
from agentrel_gateway.service import SAY_ACCEPTED, SAY_NOT_SHOWN, SAY_RECORD, NoSignature, Outcome, say_record

from tests.unit.test_gateway import call, chain_ok, receipts, run
from tests.unit.test_gateway_accepted import NOTHING, Bank, later, says_done
from tests.unit.test_gateway_mcp import agent, env, make  # noqa: F401 - fixtures
from tests.unit.test_gateway_refresh import last, refund, start

EMPTY = httpx.Response(200, json={})
KEY = "execute_refund:idem-0001"


def tools(status: dict | None = None, **more) -> dict:
    """The refund's answer shows it with `status: completed`, and so does its record."""
    out = says_done("completed")
    look = out["execute_refund"]["reconcile"]
    look["status"] = status or {"field": "refunds.status", "done": ["completed"], "failed": ["failed"]}
    look |= more
    return out


async def ready(env, sid: str, status: str = "completed", answer: httpx.Response = EMPTY, **kw):  # noqa: F811
    gw, _ = make(env, **{"tools": tools(), **kw})
    await start(gw, sid)
    bank = Bank(gw, answer)
    bank.status = status
    return gw, bank


async def paid(env, sid: str, *args, **kw):  # noqa: F811
    gw, bank = await ready(env, sid, *args, **kw)
    return gw, bank, await call(gw, sid, "execute_refund", refund())


def reconciled(gw) -> list[dict]:
    return [r.payload for r in receipts(gw) if r.payload.get("kind") == "reconcile"]


@pytest.mark.parametrize(
    ("status", "code", "outcome", "carried_out"),
    [
        ("completed", 200, "committed", {KEY: True}),
        ("failed", 422, "not_committed", {}),  # not carried out: the agent may try again
        ("pending", 202, "undecided", {KEY: False}),
        ("a state nobody thought of", 202, "undecided", {KEY: False}),
    ],
)
@run
async def test_the_agent_hears_what_the_record_shows(env, status, code, outcome, carried_out):  # noqa: F811
    gw, bank, a = await paid(env, f"first-{outcome}-{len(status)}", status)
    assert (a.status, a.headers["x-agentrel-note"]) == (code, say_record(outcome, "find_refund"))
    assert a.body == EMPTY.content and bank.asked == ["idem-0001"]  # one look, the tool's own words stay
    assert next(iter(gw.sessions.values())).carried_out == carried_out
    # the call is signed as it was answered, and what became of it after it, as when it is found out later
    made = next(r.payload for r in receipts(gw) if r.payload["receipt_id"] == a.headers["x-agentrel-receipt"])
    assert made["upstream"]["status"] == 200 and made["upstream"]["unknown"] is True
    found = [(r["reconciles"], r["outcome"], r["lookup"]["tool"]) for r in reconciled(gw)]
    decided = outcome != "undecided"
    assert found == ([(made["receipt_id"], outcome, "find_refund")] if decided else [])
    assert gw.health()["unresolved"] == (0 if decided else 1)
    chain_ok(gw)
    if not decided:  # and it is followed as before
        bank.status = "completed"
        gw._looked.clear()
    assert await gw.reconcile() == {**NOTHING, "committed": 0 if decided else 1}
    assert len(reconciled(gw)) == 1


@run
async def test_a_record_that_is_not_there_is_no_no(env):  # noqa: F811
    gw, bank = await ready(env, "first-none", tools=tools(settle_s=0))
    bank.visible = False
    a = await call(gw, "first-none", "execute_refund", refund())
    assert (a.status, a.headers["x-agentrel-note"]) == (
        202,
        say_record("undecided", "find_refund"),
    ) and not reconciled(gw)


@run
async def test_nobody_is_asked_when_the_answer_already_says_it(env):  # noqa: F811
    """Done, refused, or taken by a tool that says itself that it will be later."""
    for i, (answer, code, note) in enumerate(
        [
            (later(200, status="completed"), 200, None),
            (later(202), 202, SAY_ACCEPTED),
            (later(500), 500, None),
        ]
    ):
        _, bank, a = await paid(env, f"first-says-{i}", answer=answer)
        assert (a.status, a.headers.get("x-agentrel-note"), bank.asked) == (code, note, [])


@run
async def test_without_a_lookup_only_the_answer_is_spoken_of(env):  # noqa: F811
    without = tools()
    del without["execute_refund"]["reconcile"]
    _, _, a = await paid(env, "first-no-lookup", tools=without)
    assert (a.status, a.headers["x-agentrel-note"]) == (202, SAY_NOT_SHOWN)


async def read_as(env, sid: str, seen: httpx.Response | Exception, **kw):  # noqa: F811
    gw, bank = await ready(env, sid, **kw)

    async def look(_key):
        if isinstance(seen, Exception):
            raise seen
        return seen

    bank.look = look
    return gw, await call(gw, sid, "execute_refund", refund())


@pytest.mark.parametrize(
    "seen",
    [
        httpx.Response(503, json={"refunds": [{"status": "completed"}]}),
        httpx.Response(401),
        httpx.Response(200, json={"items": []}),  # another schema
        httpx.Response(200, content=b"<html>please sign in"),
        httpx.ConnectError("down"),
        RuntimeError("a fault of our own"),
    ],
)
@run
async def test_a_record_that_cannot_be_read_says_nothing(env, seen):  # noqa: F811
    """And the agent is not told that somebody looked. The call was made: its answer goes out."""
    gw, a = await read_as(env, "first-unread", seen)
    assert (a.status, a.headers["x-agentrel-note"], a.body) == (202, SAY_NOT_SHOWN, EMPTY.content)
    assert gw.health()["unresolved"] == 1 and not reconciled(gw)


@pytest.mark.parametrize(
    ("page", "code", "note"),
    [
        (200, 200, say_record("committed", "find_refund")),
        (422, 422, say_record("not_committed", "find_refund")),
        (202, 202, say_record("undecided", "find_refund")),
        (429, 202, SAY_NOT_SHOWN),  # about the question, not about the work
        (503, 202, SAY_NOT_SHOWN),
    ],
)
@run
async def test_a_status_page_that_says_it_with_its_code(env, page, code, note):  # noqa: F811
    given = tools()
    look = given["execute_refund"]["reconcile"]
    del look["status"], look["found"]
    look["status_code"] = {"done": [200], "failed": [422]}
    _, a = await read_as(env, f"first-page-{page}", httpx.Response(page), tools=given)
    assert (a.status, a.headers["x-agentrel-note"]) == (code, note)


# ------------------------------------------------------------------ a record that is compared with the call

AMOUNT = {"field": "refunds.amount", "done": ["{amount}"]}


def holds(amount) -> httpx.Response:
    return httpx.Response(200, json={"refunds": [{"amount": amount}]})


@pytest.mark.parametrize(
    ("amount", "code"),
    [(1000.0, 200), (1000, 200), ("1000.00", 200), (10, 202), (None, 202), ("{amount}", 202)],
)
@run
async def test_the_record_shows_what_the_call_asked_for(env, amount, code):  # noqa: F811
    gw, a = await read_as(env, "first-asked", holds(amount), tools=tools(AMOUNT))
    assert a.status == code
    if code == 202:  # kept with the call, so that a later round, also after a restart, compares the same
        gw2, _ = make(env, tools=tools(AMOUNT))
        bank = Bank(gw2, EMPTY)
        bank.look = lambda _key: asyncio.sleep(0, holds(1000))
        assert (await gw2.reconcile())["committed"] == 1


@pytest.mark.parametrize("listed", [True, False])
@run
async def test_also_for_a_call_that_a_crash_cut_short(env, listed):  # noqa: F811
    """Killed before the call was listed to be looked up, or after that."""
    gw, _ = await ready(env, "first-crash", tools=tools(AMOUNT))

    def killed(*_a, **_kw):
        raise SystemExit("killed")

    if listed:
        gw._sign = killed
    else:
        gw.unresolved.add = killed
    with pytest.raises(SystemExit):
        await call(gw, "first-crash", "execute_refund", refund())
    gw2, _ = make(env, tools=tools(AMOUNT))
    bank = Bank(gw2, EMPTY)
    bank.look = lambda _key: asyncio.sleep(0, holds(1000))
    assert gw2.recovered == 1 and (await gw2.reconcile())["committed"] == 1


@run
async def test_a_call_kept_by_an_older_gateway_is_not_guessed(env):  # noqa: F811
    gw, a = await read_as(env, "first-old", holds(None), tools=tools(AMOUNT))
    (kept,) = gw.unresolved.all()
    gw.unresolved.add(kept.pop("receipt_id"), {k: v for k, v in kept.items() if k != "asked"})
    gw._looked.clear()
    assert await gw.reconcile() == {**NOTHING, "undecided": 1}


def test_a_secret_is_not_kept_to_be_compared(env):  # noqa: F811
    given = tools({"field": "refunds.pin", "done": ["{pin}"]})
    given["execute_refund"]["secret_args"] = ["pin"]
    with pytest.raises((ConfigError, ValueError), match="cannot use secret arguments"):
        make(env, tools=given)


# ------------------------------------------------------------------ time, faults, and two that look


@run
async def test_the_agent_does_not_wait_longer_than_for_the_tool_itself(env):  # noqa: F811
    gw, bank = await ready(env, "first-slow")
    next(iter(gw.config.upstreams.values())).timeout_s = 0.3
    bank.delay = 5
    began = asyncio.get_running_loop().time()
    a = await call(gw, "first-slow", "execute_refund", refund())
    assert asyncio.get_running_loop().time() - began < 1.5
    assert (a.status, a.headers["x-agentrel-note"]) == (202, SAY_NOT_SHOWN)
    bank.delay = 0
    gw._looked.clear()
    assert (await gw.reconcile())["committed"] == 1  # nothing is lost by it


@run
async def test_a_tool_that_took_all_its_time_leaves_none_to_look(env):  # noqa: F811
    gw, bank = await ready(env, "first-late")
    next(iter(gw.config.upstreams.values())).timeout_s = 0.0001
    a = await call(gw, "first-late", "execute_refund", refund())
    assert (a.status, bank.asked) == (202, [])


@run
async def test_what_cannot_be_signed_is_not_told(env):  # noqa: F811
    gw, _ = await ready(env, "first-unsigned")
    real = gw._sign

    async def away(body, *rest):
        if body.get("kind") == "reconcile":
            raise NoSignature("the key's service is away")
        return await real(body, *rest)

    gw._sign = away
    a = await call(gw, "first-unsigned", "execute_refund", refund())
    assert (a.status, a.headers["x-agentrel-note"]) == (202, SAY_NOT_SHOWN)
    gw._sign = real
    gw._looked.clear()
    assert (await gw.reconcile())["committed"] == 1


@run
async def test_the_round_in_the_background_does_not_sign_it_too(env):  # noqa: F811
    """Its list was read while the agent still waited. It comes to the call then, and again afterwards."""
    gw, bank = await ready(env, "first-two")
    bank.delay = 0.2
    waiting = asyncio.create_task(call(gw, "first-two", "execute_refund", refund()))
    while not bank.asked:
        await asyncio.sleep(0.005)
    old = gw.unresolved.all()
    assert len(old) == 1 and await gw.reconcile() == {**NOTHING, "undecided": 1}
    assert (await waiting).status == 200 and len(bank.asked) == 1
    gw.unresolved.all = lambda: old
    gw._looked.clear()
    assert await gw.reconcile() == {**NOTHING, "undecided": 1}
    assert len(bank.asked) == len(reconciled(gw)) == 1
    chain_ok(gw)


@run
async def test_a_refused_answer_tells_nothing_of_the_record(env):  # noqa: F811
    """The policy found that the answer is about somebody else. Whether it was done is not for this agent."""
    gw, bank = await ready(env, "first-held")
    gw._held_back = lambda *_: Outcome(
        refusal={"code": "guardrail", "outcome": "BLOCK", "reason": "not yours"}
    )
    a = await call(gw, "first-held", "execute_refund", refund())
    assert a.status == 403 and "x-agentrel-note" not in a.headers and bank.asked == []


@run
async def test_an_earlier_yes_is_not_taken_back(env):  # noqa: F811
    gw, bank = await ready(env, "first-twice")
    assert (await call(gw, "first-twice", "execute_refund", refund())).status == 200
    bank.status = "failed"
    await call(gw, "first-twice", "execute_refund", refund())
    assert next(iter(gw.sessions.values())).carried_out == {KEY: True}


@pytest.mark.parametrize(("status", "outcome"), [("completed", "committed"), ("failed", "not_committed"),
                                                 ("pending", "undecided")])  # fmt: skip
@run
async def test_over_mcp_the_model_reads_it(env, status, outcome):  # noqa: F811
    gw, _ = await ready(env, "first-mcp", status)
    async with agent(gw, "first-mcp") as client:
        got = await client.call_tool("execute_refund", refund())
    assert [json.loads(got.content[0].text), got.content[1].text] == [{}, say_record(outcome, "find_refund")]
    assert bool(got.is_error) is (outcome == "not_committed")
    assert last(gw)["kind"] == ("call" if outcome == "undecided" else "reconcile")


def test_a_note_fits_in_a_header():
    for note in (SAY_ACCEPTED, SAY_NOT_SHOWN, *SAY_RECORD.values()):
        assert note.isascii() and "\n" not in note
    assert set(SAY_RECORD) == set(service.Found.__args__)
