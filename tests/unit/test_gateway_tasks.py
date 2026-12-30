"""Work that a tool starts and that goes on after its answer (ADR-0069, the Tasks extension of MCP): the
gateway asks for it until it is over, and reads its end like an answer that came at once."""

import asyncio
import json
import time
from typing import Any

import pytest
from agentrel_gateway.service import SAY_STARTED, SAY_WAITS, ToolGateway

from tests.unit.archive import SLOW, Archive, again, agent, ended, office, over_http, signed, task, text
from tests.unit.test_gateway import run

FLOOR = {"floor": "3"}
READY = {"list": "L-7", "state": "ready"}
RECORD = {
    "tool": "lookup_list",
    "args": {"floor": "floor"},
    "found": "list",
    "settle_s": 0,
    "status": {"field": "list.state", "done": ["ready"], "failed": ["broken"]},
}
DECIDES = {"list_badges": {"reconcile": {**RECORD, "decides": True}}}


async def start(gw: ToolGateway, args: dict[str, Any] = FLOOR, **kw: Any) -> Any:
    async with agent(gw, **kw) as c:
        return await c.call_tool("list_badges", args)


async def later(gw: ToolGateway) -> list[str]:
    """What the gateway signs of the work when it asks again."""
    gw._looked = dict.fromkeys(gw._looked, 0.0)
    for e in gw.unresolved.all():  # as if the time between two looks had passed
        if "task" in e:
            gw.unresolved.add(e["receipt_id"], {**e, "task": {**e["task"], "every_s": 0}})
    await gw.reconcile()
    return [p["outcome"] for p in signed(gw, "reconcile")]


# ------------------------------------------------------------------ over in time


@pytest.mark.parametrize("way", ["mcp", "http"])
@run
async def test_the_agent_gets_the_result_as_if_the_tool_had_been_slow(tmp_path, monkeypatch, way):
    gw, archive = office(tmp_path, monkeypatch)
    archive.work["w-1"] = ["working", "working", ended(READY)]
    if way == "mcp":
        r = await start(gw)
        assert r.structured_content == READY and not r.is_error and text(r) == json.dumps(READY)
    else:
        a = await gw.call("list_badges", FLOOR, over_http())
        assert a.status == 200 and json.loads(a.body)["structuredContent"] == READY
    (p,) = signed(gw)
    assert "unknown" not in p["upstream"] and p["upstream"]["result_digest"] and gw.unresolved.count() == 0
    assert archive.headers == ["w-1"] * 3  # by this a balancer finds the server that has the work


@run
async def test_it_asks_as_often_as_the_server_wishes(tmp_path, monkeypatch):
    gw, archive = office(tmp_path, monkeypatch, server={"timeout_s": 2})
    archive.work["w-1"] = [task("working", 500), task("working", 500), ended(READY)]
    began = time.monotonic()
    await start(gw)
    at = [t for t, _ in archive.looks]
    assert len(at) == 3 and at[1] - at[0] >= 0.5 and at[2] - at[1] >= 0.5
    assert time.monotonic() - began < 1.7


@run
async def test_it_does_not_wait_for_a_look_that_would_come_too_late(tmp_path, monkeypatch):
    """The server says "ask me in a minute", and the tool has one second."""
    gw, archive = office(tmp_path, monkeypatch)
    archive.starts, archive.work["w-1"] = SLOW, [ended(READY)]
    began = time.monotonic()
    r = await start(gw)
    assert text(r) == SAY_STARTED and time.monotonic() - began < 0.5 and archive.looks == []


@run
async def test_work_that_was_over_at_once(tmp_path, monkeypatch):
    """The first answer can say "completed" already. It has no result: that has to be fetched."""
    gw, archive = office(tmp_path, monkeypatch)
    archive.starts, archive.work["w-1"] = "completed", [ended(READY)]
    began = time.monotonic()
    assert (await start(gw)).structured_content == READY and time.monotonic() - began < 0.19


@run
async def test_a_look_that_fails_says_nothing_about_the_work(tmp_path, monkeypatch):
    gw, archive = office(tmp_path, monkeypatch, server={"timeout_s": 3})
    archive.work["w-1"] = [ValueError("a hiccup"), task("asleep"), ended(READY)]  # and a state nobody knows
    assert (await start(gw)).structured_content == READY


# ------------------------------------------------------------------ not over in time


@pytest.mark.parametrize("way", ["mcp", "http"])
@run
async def test_the_agent_hears_that_it_is_not_done(tmp_path, monkeypatch, way):
    gw, archive = office(tmp_path, monkeypatch)
    archive.work["w-1"] = ["working"]
    if way == "mcp":
        assert text(await start(gw)) == SAY_STARTED
    else:
        a = await gw.call("list_badges", FLOOR, over_http())
        assert a.status == 202 and SAY_STARTED in a.body.decode()
    (p,) = signed(gw)
    assert p["upstream"]["unknown"] is True and p["upstream"]["status"] == 200  # accepted, and open
    assert await later(gw) == []
    archive.work["w-1"] = [ended(READY)]
    assert await later(gw) == ["committed"]
    (r,) = signed(gw, "reconcile")
    assert r["reconciles"] == p["receipt_id"] and r["lookup"]["tool"] == "list_badges"
    assert await later(gw) == ["committed"] and gw.unresolved.count() == 0


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize(
    "end",
    [
        ended({"error": "no paper"}, error=True),
        task("failed", error={"code": -32603, "message": "disk full"}),
        "cancelled",
    ],
)
@run
async def test_work_that_failed_is_not_done_and_still_counts(tmp_path, monkeypatch, end, late):
    """It had begun, so it can have changed something. A total does not get it back."""
    most = {"lists": {"max": 1, "per": "day", "of": {"list_badges": "calls"}}}
    gw, archive = office(tmp_path, monkeypatch, totals=most)
    archive.starts, archive.work["w-1"] = SLOW if late else None, [end]
    r = await start(gw)
    if late:
        assert await later(gw) == ["not_committed"]
    else:
        assert r.is_error and signed(gw)[0]["upstream"]["tool_error"] is True
        assert any(w in text(r) for w in ("no paper", "disk full", "cancelled"))
    assert "total" in text(await start(gw))


@run
async def test_work_that_waits_for_its_user(tmp_path, monkeypatch):
    """The question inside running work comes another way, and the gateway does not pass that on. It says
    so, and does not let it look like work that goes on."""
    gw, archive = office(tmp_path, monkeypatch)
    from tests.unit.archive import form

    ask = {"sure": form().model_dump(mode="json", by_alias=True, exclude_none=True)}
    archive.work["w-1"] = [task("input_required", inputRequests=ask)]
    r = await start(gw)
    assert text(r) == SAY_WAITS and len(archive.looks) == 1
    assert await later(gw) == [] and gw.unresolved.count() == 1


# ------------------------------------------------------------------ "completed" is the tool's word


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize(
    ("record", "signs"), [("ready", "committed"), ("broken", "not_committed"), ("writing", None)]
)
@run
async def test_a_record_that_decides_still_decides(tmp_path, monkeypatch, record, signs, late):
    gw, archive = office(tmp_path, monkeypatch, tools=DECIDES)
    archive.list = {"id": "L-7", "state": record}
    archive.starts, archive.work["w-1"] = SLOW if late else None, [ended(READY)]
    r = await start(gw)
    if late:
        assert text(r) == SAY_STARTED
        await later(gw)
    found = signed(gw, "reconcile")
    assert [p["outcome"] for p in found] == ([signs] if signs else [])
    assert all(p["lookup"]["tool"] == "lookup_list" for p in found)
    if not signs:
        archive.work.clear()  # the server has forgotten the work, and that does not matter any more
        archive.list["state"] = "ready"
        assert await later(gw) == ["committed"]


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize(("floor", "outcome"), [("3", "committed"), ("4", "not_committed")])
@run
async def test_its_result_is_compared_with_what_was_asked(tmp_path, monkeypatch, floor, outcome, late):
    """`{floor}`: the arguments are gone by the time the work ends, so those that are needed are kept."""
    shows = {"answer": {"field": "floor", "done": ["{floor}"], "failed": ["4"]}}
    gw, archive = office(tmp_path, monkeypatch, tools={"list_badges": shows})
    archive.starts, archive.work["w-1"] = SLOW if late else None, [ended({"floor": floor})]
    r = await start(gw)
    if not late:
        assert r.is_error is (outcome != "committed")
        return
    assert await later(gw) == [outcome]


@run
async def test_the_record_is_asked_by_the_number_in_the_result(tmp_path, monkeypatch):
    look = {**RECORD, "args": {}, "args_from_answer": {"list_id": "list"}, "decides": True}
    gw, archive = office(tmp_path, monkeypatch, tools={"list_badges": {"reconcile": look}})
    archive.list = {"id": "L-7", "state": "writing"}
    archive.starts = SLOW
    await start(gw)
    archive.work["w-1"] = [ended(READY)]
    assert await later(gw) == []
    (e,) = gw.unresolved.all()
    assert e["args"] == {"list_id": "L-7"} and "task" not in e
    archive.list["state"] = "ready"
    assert await later(gw) == ["committed"]


# ------------------------------------------------------------------ the server forgets, the gateway stops


@pytest.mark.parametrize("record", [True, False])
@run
async def test_the_server_does_not_know_the_work_any_more(tmp_path, monkeypatch, record):
    gw, archive = office(
        tmp_path, monkeypatch, tools={"list_badges": {"reconcile": RECORD}} if record else None
    )
    archive.list = {"id": "L-7", "state": "ready"}
    archive.starts = SLOW
    await start(gw)
    archive.work.clear()
    assert await later(gw) == (["committed"] if record else [])
    assert gw.unresolved.count() == 0  # without a record nobody can say it: it stays open for a person


@run
async def test_a_gateway_that_is_killed_while_it_waits_asks_again(tmp_path, monkeypatch):
    gw, archive = office(tmp_path, monkeypatch, server={"timeout_s": 30})
    archive.work["w-1"] = ["working"]
    call = asyncio.create_task(gw.call("list_badges", FLOOR, over_http()))
    while not archive.looks:
        await asyncio.sleep(0.02)
    call.cancel()  # nothing of it is signed: the next process finds what was on disk
    with pytest.raises(asyncio.CancelledError):
        await call
    assert signed(gw) == []
    gw = again(tmp_path, archive)
    (p,) = signed(gw)
    assert p["upstream"]["unknown"] is True and gw.unresolved.count() == 1
    archive.work["w-1"] = [ended(READY)]
    assert await later(gw) == ["committed"]


@run
async def test_a_restart_goes_on_asking(tmp_path, monkeypatch):
    gw, archive = office(tmp_path, monkeypatch)
    archive.starts = SLOW
    await start(gw)
    gw = again(tmp_path, archive)
    archive.work["w-1"] = [ended(READY)]
    assert await later(gw) == ["committed"]


@run
async def test_a_round_does_not_ask_before_the_server_wants_it(tmp_path, monkeypatch):
    gw, archive = office(tmp_path, monkeypatch)
    archive.starts, archive.work["w-1"] = SLOW, ["working"]
    await start(gw)
    before = len(archive.looks)
    for ago in (0, 30):
        gw._looked = {k: time.time() - ago for k in gw._looked}
        await gw.reconcile()
    assert len(archive.looks) == before
    gw._looked = {k: time.time() - 61 for k in gw._looked}
    await gw.reconcile()
    assert len(archive.looks) == before + 1


@run
async def test_work_that_has_only_started_is_not_already_done(tmp_path, monkeypatch):
    """The agent tries again with the same key. While the work runs nobody may tell it "already done", and
    once it has failed the key is free for another try."""
    keyed = {"list_badges": {"idempotency": {"key_arg": "key"}}}
    gw, archive = office(tmp_path, monkeypatch, policy=keyed)
    archive.starts, archive.work["w-1"] = SLOW, ["cancelled"]
    await start(gw, {**FLOOR, "key": "k-1"})
    (session,) = gw.sessions.values()
    assert list(session.carried_out.values()) == [False]  # sent, and not known to be done
    assert await later(gw) == ["not_committed"]
    archive.starts, archive.work["w-1"] = None, [ended(READY)]
    assert (await start(gw, {**FLOOR, "key": "k-1"})).structured_content == READY


# ------------------------------------------------------------------ who is offered what


@run
async def test_only_the_agents_calls_may_take_long(tmp_path, monkeypatch):
    """The gateway reads records itself. It needs those now, so it does not say that it could wait."""
    gw, archive = office(tmp_path, monkeypatch, tools=DECIDES)
    archive.work["w-1"] = [ended(READY)]
    await start(gw)
    work, look = archive.offered
    assert list(work["extensions"]) == ["io.modelcontextprotocol/tasks"] and "extensions" not in look


@run
async def test_a_record_that_answers_with_a_number_is_not_read(tmp_path, monkeypatch):
    """A careless server starts work for a lookup too. That decides nothing."""
    look = {**RECORD, "tool": "lookup_list", "decides": True}
    gw, archive = office(tmp_path, monkeypatch, tools={"list_badges": {"reconcile": look}})
    real = archive.call

    async def call(ctx: Any, p: Any) -> Any:
        if p.name == "lookup_list":
            return {"resultType": "task", "taskId": "w-2", **task("completed")}
        return await real(ctx, p)

    archive.call = call  # type: ignore
    gw = again(tmp_path, archive)
    archive.work["w-1"] = archive.work["w-2"] = [ended(READY)]
    r = await start(gw)
    assert "does not show" in text(r) and signed(gw, "reconcile") == [] and gw.unresolved.count() == 1


@run
async def test_the_headers_of_the_call_go_with_every_look(tmp_path, monkeypatch):
    """The server may need them to know whose work it is."""
    archive, seen = Archive(), []
    real = archive.look

    async def look(ctx: Any, p: Any) -> Any:
        seen.append(ctx.request.headers.get("x-office"))
        return await real(ctx, p)

    archive.look = look  # type: ignore
    gw, _ = office(tmp_path, monkeypatch, archive, server={"forward_headers": ["X-Office"]})
    archive.starts = SLOW
    await gw.call("list_badges", FLOOR, {**over_http(), "X-Office": "berlin"})
    archive.work["w-1"] = [ended(READY)]
    assert await later(gw) == ["committed"] and set(seen) == {"berlin"}


@pytest.mark.parametrize("wish", [1e300, "inf", "nan", -5])
@run
async def test_no_wish_of_a_server_makes_its_work_forgotten(tmp_path, monkeypatch, wish):
    """ "Ask me in a year", or something that is no time at all. It is asked once an hour at least."""
    gw, archive = office(tmp_path, monkeypatch)
    archive.starts, archive.work["w-1"] = {**SLOW, "pollIntervalMs": wish}, [ended(READY)]
    r = await start(gw)
    if text(r) == SAY_STARTED:
        gw._looked = {k: time.time() - 3601 for k in gw._looked}
        await gw.reconcile()
        assert [p["outcome"] for p in signed(gw, "reconcile")] == ["committed"]
    else:
        assert r.structured_content == READY


@pytest.mark.parametrize("number", ["a\r\nX-Evil: 1", "ü-ş", "", " w ", "x" * 20_000])
@run
async def test_the_number_goes_back_as_the_server_gave_it(tmp_path, monkeypatch, number):
    """It is sent in a header too, and nothing in it can become a header of its own."""
    archive = Archive()
    real = archive.call

    async def call(ctx: Any, p: Any) -> Any:
        return {**await real(ctx, p), "taskId": number}

    archive.call = call  # type: ignore
    gw, _ = office(tmp_path, monkeypatch, archive)
    archive.work[number] = [ended(READY)]
    assert (await start(gw)).structured_content == READY
