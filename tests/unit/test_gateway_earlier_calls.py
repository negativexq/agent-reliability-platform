"""The agent asks the gateway what became of its earlier calls (ADR-0070): work that ended after the answer, a
tool that did not answer in time, a gateway that was killed meanwhile."""

import asyncio
import json
import threading
import time
from typing import Any

import pytest
import yaml
from agentrel_gateway import earlier
from agentrel_gateway.earlier import (
    NEWS,
    NEWS_NOT_NOW,
    POINT,
    POINT_NOT_NOW,
    SAY_NOBODY,
    SAY_NONE,
    SAY_STILL,
    TOOL,
)
from agentrel_gateway.service import SAY_STARTED

from tests.support.waits import WAIT_S, soon
from tests.unit.archive import SLOW, again, agent, ended, office, over_http, signed, task, text
from tests.unit.test_gateway import run
from tests.unit.test_gateway_subject import ACTOR, subject_config, token
from tests.unit.test_gateway_tasks import DECIDES, FLOOR, READY, RECORD, later

ASKS = {TOOL: {}}
FAILED = task("failed", error={"code": -32603, "message": "the printer has no blank badges left"})


def shop(tmp_path, monkeypatch, policy: dict[str, Any] | None = None, **kw: Any):
    gw, archive = office(tmp_path, monkeypatch, policy={**ASKS, **(policy or {})}, **kw)
    archive.starts = SLOW
    archive.work["w-1"] = ["working"]
    return gw, archive


def patient(tmp_path, monkeypatch):
    """Nobody gives up while the test holds the server's answer back, also on a slow machine."""
    monkeypatch.setattr(earlier, "LOOK_S", WAIT_S)
    return shop(tmp_path, monkeypatch, server={"timeout_s": WAIT_S})


async def start(gw, args: dict[str, Any] = FLOOR, **kw: Any) -> Any:
    async with agent(gw, **kw) as c:
        return await c.call_tool("list_badges", args)


async def asks(gw, **kw: Any) -> list[dict[str, Any]]:
    async with agent(gw, **kw) as c:
        r = await c.call_tool(TOOL, {})
    assert not r.is_error and json.loads(r.content[0].text) == r.structured_content
    return r.structured_content["calls"]


def a_minute_later(gw) -> None:
    """As often as the server wishes is once a minute here."""
    gw._looked = {k: v - 61 for k, v in gw._looked.items()}


# ------------------------------------------------------------------ what it hears


@pytest.mark.parametrize("who", ["the agent", "the round"])
@pytest.mark.parametrize(
    ("end", "outcome", "has"),
    [
        (ended(READY), "done", {"result": READY}),
        (ended({"error": "no paper"}, error=True), "not done", {"result": {"error": "no paper"}}),
        (FAILED, "not done", {"result": "the printer has no blank badges left"}),
        (task("cancelled"), "not done", {}),
    ],
)
@run
async def test_it_hears_how_the_work_ended(tmp_path, monkeypatch, end, outcome, has, who):
    """Whoever looks first: it is signed once, and says the same."""
    gw, archive = shop(tmp_path, monkeypatch)
    assert text(await start(gw)) == f"{SAY_STARTED} {POINT}"
    archive.work["w-1"] = [end]
    if who == "the round":
        await later(gw)
    a_minute_later(gw)
    for _ in range(2):
        (c,) = await asks(gw)
        assert (c["tool"], c["arguments"], c["outcome"]) == ("list_badges", FLOOR, outcome)
        assert {k: v for k, v in c.items() if k == "result"} == has
    work, *asked = signed(gw)
    (became,) = signed(gw, "reconcile")
    assert became["reconciles"] == work["receipt_id"]
    assert [p["tool"] for p in asked] == [TOOL] * 2 and asked[0]["upstream"]["result_digest"]
    assert "1 earlier calls, 0 of them still open" in asked[0]["reason"]


@run
async def test_while_it_runs_the_server_is_not_asked_more_often_than_it_wishes(tmp_path, monkeypatch):
    gw, archive = shop(tmp_path, monkeypatch)
    await start(gw)
    for _ in range(5):
        (c,) = await asks(gw)
        assert c["outcome"] == "not known yet" and c["says"] == SAY_STILL and "result" not in c
    assert archive.looks == []
    a_minute_later(gw)
    await asks(gw)
    await asks(gw)
    assert len(archive.looks) == 1


@run
async def test_two_pieces_of_the_same_work_are_told_apart(tmp_path, monkeypatch):
    """By what was asked for. An argument that is secret is not among it."""
    gw, archive = shop(tmp_path, monkeypatch, tools={"list_badges": {"secret_args": ["pin"]}})
    real, n = archive.call, iter("12")

    async def call(ctx: Any, p: Any) -> Any:
        return {**await real(ctx, p), "taskId": f"w-{next(n)}"}

    archive.call = call  # type: ignore
    gw = again(tmp_path, archive)
    await start(gw, {"floor": "3", "pin": "4711"})
    await start(gw, {"floor": "4", "pin": "4711"})
    archive.work = {"w-1": [FAILED], "w-2": [ended(READY)]}
    a_minute_later(gw)
    found = await asks(gw)
    assert [(c["arguments"], c["outcome"]) for c in found] == [
        ({"floor": "3"}, "not done"),
        ({"floor": "4"}, "done"),
    ]
    assert "4711" not in json.dumps(found) and found[1]["result"] == READY


@run
async def test_over_http_it_is_a_tool_like_any_other(tmp_path, monkeypatch):
    gw, archive = shop(tmp_path, monkeypatch)
    a = await gw.call("list_badges", FLOOR, over_http())
    assert a.status == 202 and a.headers["x-agentrel-note"] == POINT
    archive.work["w-1"] = [ended(READY)]
    a_minute_later(gw)
    a = await gw.call(TOOL, {}, over_http())
    (c,) = json.loads(a.body)["structuredContent"]["calls"]
    assert a.status == 200 and c["outcome"] == "done" and a.headers["x-agentrel-receipt"]


@run
async def test_nothing_was_open(tmp_path, monkeypatch):
    """An empty list is no proof that nothing was done, and a model could take it for one."""
    gw, archive = shop(tmp_path, monkeypatch)
    archive.starts, archive.work["w-1"] = None, [ended(READY)]
    r = await start(gw)
    assert r.structured_content == READY and POINT not in text(r)
    async with agent(gw) as c:
        r = await c.call_tool(TOOL, {})
    assert r.structured_content == {"calls": [], "says": SAY_NONE}


# ------------------------------------------------------------------ not only work that was started


@pytest.mark.parametrize("record", ["ready", "broken", None])
@run
async def test_a_tool_that_did_not_answer_in_time(tmp_path, monkeypatch, record):
    """The agent heard an error, and the work may be done all the same."""
    look = {"list_badges": {"reconcile": RECORD}}
    gw, archive = shop(tmp_path, monkeypatch, tools=look, server={"timeout_s": 0.3})
    real = archive.call

    async def call(ctx: Any, p: Any) -> Any:
        if p.name == "list_badges":
            await asyncio.sleep(0.6)
        return await real(ctx, p)

    archive.call = call  # type: ignore
    gw = again(tmp_path, archive)
    r = await start(gw)
    assert r.is_error and text(r).endswith(POINT)
    archive.list = {"id": "L-7", "state": record or "writing"}
    (c,) = await asks(gw)
    assert c["outcome"] == {"ready": "done", "broken": "not done", None: "not known yet"}[record]
    assert "lookup_list" in c["says"] if record else "twice" in c["says"]


@run
async def test_nobody_can_say_it(tmp_path, monkeypatch):
    """The server has forgotten the work, and there is no record. The agent is not sent to ask in vain."""
    gw, archive = shop(tmp_path, monkeypatch)
    await start(gw)
    archive.work.clear()
    a_minute_later(gw)
    (c,) = await asks(gw)
    assert c["outcome"] == "not known" and c["says"] == SAY_NOBODY
    assert await asks(gw) == [c]


@run
async def test_nobody_could_be_asked_from_the_start(tmp_path, monkeypatch):
    """No number and no record. It is listed, and the agent does not hear that asking would help."""
    gw, archive = shop(tmp_path, monkeypatch, server={"timeout_s": 0.2})

    async def call(ctx: Any, p: Any) -> Any:
        await asyncio.sleep(0.5)

    real, archive.call = archive.call, call  # type: ignore
    gw = again(tmp_path, archive)
    r = await start(gw)
    assert r.is_error and POINT not in text(r) and (await asks(gw))[0]["says"] == SAY_NOBODY
    archive.call = real  # type: ignore
    assert NEWS not in await other(again(tmp_path, archive))  # it was told so with its answer


@run
async def test_work_that_waits_for_its_user(tmp_path, monkeypatch):
    gw, archive = shop(tmp_path, monkeypatch)
    await start(gw)
    archive.work["w-1"] = [task("input_required", 60_000, inputRequests={})]
    await later(gw)
    assert NEWS not in await other(gw)  # it is not over
    gw = again(tmp_path, archive)  # it asks again, as after every start, and says the same
    assert NEWS not in await other(gw)
    assert [c["says"] for c in await asks(gw)] == [earlier.SAY_STILL_WAITS]


@run
async def test_the_first_record_can_wait_and_the_agent_does_not(tmp_path, monkeypatch):
    """The work was not done, and that is certain. Only the receipt waits for another look at the record that
    the tool writes (ADR-0067)."""
    first = {"tool": "lookup_folders", "args": {"team": "team"}, "found": "folders"}
    first["status"] = {"field": "folders.left", "done": ["none"]}  # type: ignore
    look = {"reconcile": {**RECORD, "decides": True, "settle_s": 60}, "first_record": first}
    gw, archive = shop(tmp_path, monkeypatch, tools={"list_badges": look})
    archive.list = {"id": "L-7", "state": "broken"}
    await start(gw, {**FLOOR, "team": "hr"})
    archive.work["w-1"] = [ended(READY)]
    a_minute_later(gw)
    (c,) = await asks(gw)
    assert c["outcome"] == "not done" and signed(gw, "reconcile") == []
    assert (await asks(again(tmp_path, archive)))[0] == c


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("told", ["later", "at once"])
@pytest.mark.parametrize("left", ["none", 2])
@run
async def test_a_first_record_that_was_behind(tmp_path, monkeypatch, left, told, restart):
    """The agent heard "not done, and nothing else was changed". A minute later the record that the tool
    writes shows the change: it is half done, and that is something to hear. If nothing changed, it is not."""
    first = {"tool": "lookup_folders", "args": {"team": "team"}, "found": "folders"}
    first["status"] = {"field": "folders.left", "done": ["none"]}  # type: ignore
    look = {"reconcile": {**RECORD, "decides": True, "settle_s": 60}, "first_record": first}
    gw, archive = shop(tmp_path, monkeypatch, tools={"list_badges": look})
    archive.list = {"id": "L-7", "state": "broken"}
    if told == "at once":
        archive.starts, archive.work["w-1"] = None, [ended(READY)]
    await start(gw, {**FLOOR, "team": "hr"})
    archive.work["w-1"] = [ended(READY)]
    a_minute_later(gw)
    assert [c["outcome"] for c in await asks(gw)] == ([] if told == "at once" else ["not done"])
    archive.folders["hr"] = left  # type: ignore
    (e,) = gw.unresolved.all()
    gw.unresolved.add(e.pop("receipt_id"), {**e, "settling": {**e["settling"], "until": time.time() - 1}})
    if restart:
        gw = again(tmp_path, archive)
    await gw.reconcile()
    (became,) = signed(gw, "reconcile")
    assert became.get("half_done", False) is (left == "none")
    assert (NEWS in await other(gw)) is (left == "none")
    found = await asks(gw)
    if left == "none":
        assert found[0]["outcome"] == "not done" and "half done" in found[0]["says"]
        assert NEWS not in await other(gw)
    else:
        assert not any("half done" in c["says"] for c in found)


@run
async def test_what_the_agent_was_told_at_once_is_not_told_again(tmp_path, monkeypatch):
    """The record was read before the agent heard anything."""
    gw, archive = shop(tmp_path, monkeypatch, tools=DECIDES)
    archive.starts, archive.work["w-1"] = None, [ended(READY)]
    archive.list = {"id": "L-7", "state": "broken"}
    r = await start(gw)
    assert r.is_error and POINT not in text(r) and await asks(gw) == []


# ------------------------------------------------------------------ a result is an answer like any other


@run
async def test_a_result_that_the_record_contradicts_is_not_passed_on(tmp_path, monkeypatch):
    gw, archive = shop(tmp_path, monkeypatch, tools=DECIDES)
    archive.list = {"id": "L-7", "state": "broken"}
    await start(gw)
    archive.work["w-1"] = [ended(READY)]
    a_minute_later(gw)
    (c,) = await asks(gw)
    assert c["outcome"] == "not done" and "result" not in c and "lookup_list" in c["says"]


@pytest.mark.parametrize("floor", ["3", "4"])
@run
async def test_a_result_that_belongs_to_somebody_else_is_not_passed_on(tmp_path, monkeypatch, floor):
    """The policy's `answer` rule holds for a late answer too, for the user of now."""
    rule = {"ownership": {"field": "floor", "principal": "floor"}}
    mine = {"list_badges": {"labels": ["reads_private"], "answer": rule}}
    gw, archive = shop(tmp_path, monkeypatch, mine)
    await start(gw)
    (session,) = gw.sessions.values()
    session.principal["floor"] = "3"
    archive.work["w-1"] = [ended({"floor": floor, "names": "Ayse Demir"})]
    a_minute_later(gw)
    (c,) = await asks(gw)
    assert c["outcome"] == "done" and ("Ayse" in json.dumps(c)) is (floor == "3")
    assert ("not passed on: the answer is a record of somebody else" in c["says"]) is (floor == "4")
    assert signed(gw)[-1]["decision"] == "ALLOW"


@run
async def test_a_result_that_the_server_has_thrown_away(tmp_path, monkeypatch):
    gw, archive = shop(tmp_path, monkeypatch)
    await start(gw)
    archive.work["w-1"] = [ended(READY)]
    await later(gw)
    archive.work.clear()
    (c,) = await asks(gw)
    assert c["outcome"] == "done" and c["says"].endswith(earlier.SAY_NO_RESULT) and "result" not in c


@run
async def test_a_result_that_is_a_picture(tmp_path, monkeypatch):
    gw, archive = shop(tmp_path, monkeypatch)
    await start(gw)
    picture = {"type": "image", "data": "aGk=", "mimeType": "image/png"}
    result = {"content": [{"type": "text", "text": "the plan of floor 3"}, picture]}
    archive.work["w-1"] = [task("completed", result=result)]
    a_minute_later(gw)
    async with agent(gw) as c:
        r = await c.call_tool(TOOL, {})
    assert r.structured_content["calls"][0]["result"] == "the plan of floor 3"
    assert [b.type for b in r.content] == ["text", "image"] and r.content[1].data == "aGk="


@run
async def test_what_a_late_result_brings_counts_for_the_session(tmp_path, monkeypatch):
    """The session was idle and is forgotten. The result has private data and text from outside, so what may
    not go out after that still may not."""
    policy = {
        "list_badges": {"labels": ["changes_state", "reads_private", "untrusted_input"]},
        "delete_folders": {"labels": ["external_comms"]},
    }
    gw, archive = shop(tmp_path, monkeypatch, policy)
    raw = yaml.safe_load((tmp_path / "policy.yaml").read_text())
    raw["session_risk"] = {"stops": ["external_comms"]}
    (tmp_path / "policy.yaml").write_text(yaml.safe_dump(raw))
    gw = again(tmp_path, archive)
    await start(gw)
    archive.work["w-1"] = [ended(READY)]
    gw.clock = lambda: time.monotonic() + 7200
    for p in (tmp_path / "spool" / "sessions").glob("*.json"):
        p.unlink()
    a_minute_later(gw)
    async with agent(gw) as c:
        assert not (await c.call_tool("delete_folders", {"team": "hr"})).is_error
        (one,) = (await c.call_tool(TOOL, {})).structured_content["calls"]
        assert one["result"] == READY
        assert "session_risk" in text(await c.call_tool("delete_folders", {"team": "hr"}))
    assert archive.deleted == ["hr"]


# ------------------------------------------------------------------ who may ask


@run
async def test_nobody_else_hears_of_it(tmp_path, monkeypatch):
    """Another agent under the same session id, and the same agent in another conversation."""
    gw, archive = shop(tmp_path, monkeypatch)
    await start(gw)
    archive.work["w-1"] = [ended(READY)]
    a_minute_later(gw)
    assert await asks(gw, name="b") == [] == await asks(gw, session="s-2")
    assert archive.looks == [] and len(await asks(gw)) == 1


@pytest.mark.parametrize("why", ["not in the policy", "limited", "stopped"])
@run
async def test_the_policy_decides_about_it_like_about_any_tool(tmp_path, monkeypatch, why):
    if why == "not in the policy":
        gw, archive = office(tmp_path, monkeypatch)
        archive.starts = SLOW
        assert text(await start(gw)) == SAY_STARTED  # it is not sent to a tool that it does not have
        async with agent(gw) as c:
            assert TOOL not in [t.name for t in (await c.list_tools()).tools]
            assert "tool_allowlist" in text(await c.call_tool(TOOL, {}))
        assert not gw.earlier.mine and not list((tmp_path / "spool" / "sessions").iterdir())
        return
    gw, archive = shop(tmp_path, monkeypatch, {TOOL: {"rate_limit": {"max": 1, "per": "session"}}})
    await start(gw)
    async with agent(gw) as c:
        assert TOOL in [t.name for t in (await c.list_tools()).tools]
        if why == "stopped":
            gw.stop.now = object()  # type: ignore
        else:
            assert not (await c.call_tool(TOOL, {})).is_error
        r = await c.call_tool(TOOL, {})
        assert r.is_error and ("rate_limit" if why == "limited" else "agent_stopped") in text(r)
        assert signed(gw)[-1]["decision"] == "BLOCK"


@run
async def test_a_gateway_that_only_takes_notes_answers_too(tmp_path, monkeypatch):
    limited = {TOOL: {"rate_limit": {"max": 1, "per": "session"}}}
    gw, archive = shop(tmp_path, monkeypatch, limited, mode="log_only")
    await start(gw)
    assert len(await asks(gw)) == len(await asks(gw)) == 1
    assert [p["decision"] for p in signed(gw)[1:]] == ["ALLOW", "BLOCK"]
    assert all(p["enforced"] for p in signed(gw)[1:])  # there is no way around the gateway to it


# ------------------------------------------------------------------ the user speaks of something else


async def other(gw, tool: str = "lookup_folders", **kw: Any) -> str:
    async with agent(gw, **kw) as c:
        return text(await c.call_tool(tool, {"team": "hr"}))


@run
async def test_an_answer_to_another_call_says_that_there_is_something_to_hear(tmp_path, monkeypatch):
    """Until the agent has asked, however often: the answer that said it can have been lost."""
    gw, archive = shop(tmp_path, monkeypatch)
    await start(gw)
    assert NEWS not in await other(gw)  # it is open, and the agent was told so
    archive.work["w-1"] = [FAILED]
    await later(gw)
    for _ in range(2):
        said = await other(gw)
        assert said.endswith(NEWS) and "badges" not in said  # not what became of it
    for elsewhere in ({"name": "b"}, {"session": "s-2"}):
        assert NEWS not in await other(gw, **elsewhere)
    http = await gw.call("lookup_folders", {"team": "hr"}, over_http())
    assert http.headers["x-agentrel-note"] == NEWS and NEWS not in http.body.decode()
    assert (await asks(gw))[0]["outcome"] == "not done"
    assert NEWS not in await other(gw) and NEWS not in await other(again(tmp_path, archive))


@run
async def test_a_refused_call_and_one_that_failed_say_it_too(tmp_path, monkeypatch):
    gw, archive = shop(
        tmp_path, monkeypatch, {"lookup_folders": {"rate_limit": {"max": 1, "per": "session"}}}
    )
    await start(gw)
    archive.work["w-1"] = [FAILED]
    await later(gw)
    assert (await other(gw)).endswith(NEWS)
    assert "rate_limit" in (said := await other(gw)) and said.endswith(NEWS)
    assert "Nothing was done" in (said := await deletes_all(gw)) and said.endswith(NEWS)


async def deletes_all(gw) -> str:
    async with agent(gw) as c:  # its client cannot show a question
        return text(await c.call_tool("delete_folders", {"team": "ops"}))


@run
async def test_a_stopped_agent_is_not_sent_to_ask(tmp_path, monkeypatch):
    gw, archive = shop(tmp_path, monkeypatch)
    await start(gw)
    archive.work["w-1"] = [FAILED]
    await later(gw)
    gw.stop.now = object()  # type: ignore
    assert "agent_stopped" in (said := await other(gw)) and NEWS not in said


@run
async def test_an_agent_that_may_not_ask_now_is_not_sent_back_by_that_answer(tmp_path, monkeypatch):
    gw, archive = shop(tmp_path, monkeypatch, {TOOL: {"rate_limit": {"max": 1, "per": "session"}}})
    await start(gw)
    await asks(gw)
    archive.work["w-1"] = [FAILED]
    await later(gw)
    async with agent(gw) as c:
        said = text(await c.call_tool(TOOL, {}))
    assert "rate_limit" in said and NEWS not in said


ONCE = {"rate_limit": {"max": 1, "per": "session"}}
LOOKS = {"of": {TOOL: "calls"}, "per": "day", "max": 1}


@pytest.mark.parametrize(
    ("why", "rules", "more"),
    [
        ("rate_limit", {TOOL: ONCE}, {}),
        ("rate_limit", {TOOL: {"rate_limit": {"max": 1, "per": "minute"}}}, {}),
        ("total:looks", {}, {"totals": {"looks": LOOKS}}),
        ("a person has to approve", {}, {"totals": {"looks": {**LOOKS, "action": "REQUIRE_APPROVAL"}}}),
    ],
)
@run
async def test_it_is_not_sent_to_a_tool_that_would_refuse_it(tmp_path, monkeypatch, why, rules, more):
    """It would ask, hear "no", and be sent there again by the next answer. It still hears that there is
    something, or it would tell its user that the work is done."""
    gw, archive = shop(tmp_path, monkeypatch, rules, **more)
    first = text(await start(gw))
    assert POINT in first and POINT_NOT_NOW not in first
    await asks(gw)
    archive.work["w-1"] = [FAILED]
    await later(gw)
    signed_before, calls = len(signed(gw)), len(archive.offered)
    for _ in range(3):
        said = await other(gw)
        assert said.endswith(NEWS_NOT_NOW) and NEWS not in said
    http = await gw.call("lookup_folders", {"team": "hr"}, over_http())
    assert http.headers["x-agentrel-note"] == NEWS_NOT_NOW
    assert len(signed(gw)) == signed_before + 4 and len(archive.offered) == calls + 4  # nobody was asked
    async with agent(gw) as c:
        assert why in text(await c.call_tool(TOOL, {}))  # and it is true
    archive.work["w-1"] = ["working"]
    again_started = text(await start(gw))
    assert POINT_NOT_NOW in again_started and POINT not in again_started
    if why == "rate_limit" and rules[TOOL]["rate_limit"]["per"] == "minute":
        real = time.time
        monkeypatch.setattr(time, "time", lambda: real() + 61)
        assert (await other(gw)).endswith(NEWS)  # it can ask again


@run
async def test_to_look_whether_it_may_ask_uses_nothing_up(tmp_path, monkeypatch):
    """One question a session, and ten answers that say that there is something to hear."""
    gw, archive = shop(tmp_path, monkeypatch, {TOOL: ONCE})
    await start(gw)
    archive.work["w-1"] = [FAILED]
    await later(gw)
    for _ in range(10):
        assert (await other(gw)).endswith(NEWS)
    assert (await asks(gw))[0]["outcome"] == "not done"
    assert NEWS not in (said := await other(gw)) and NEWS_NOT_NOW not in said


@pytest.mark.parametrize(
    "rule",
    [
        {"approval": {"action": "ask", "bind": ["why"]}},
        {"authentication": "required"},
        {"idempotency": {"key_arg": "key"}},
        {"arguments": {"type": "object", "required": ["why"]}},
    ],
)
@run
async def test_whatever_the_rule_is(tmp_path, monkeypatch, rule):
    gw, archive = shop(tmp_path, monkeypatch, {TOOL: rule})
    assert POINT_NOT_NOW in text(await start(gw))
    archive.work["w-1"] = [FAILED]
    await later(gw)
    assert (await other(gw)).endswith(NEWS_NOT_NOW)
    async with agent(gw) as c:
        assert (await c.call_tool(TOOL, {})).is_error


@run
async def test_a_gateway_that_only_takes_notes_sends_it_there(tmp_path, monkeypatch):
    """What the policy says is written down there, and the call is answered."""
    gw, archive = shop(tmp_path, monkeypatch, {TOOL: ONCE}, mode="log_only")
    await start(gw)
    await asks(gw)
    archive.work["w-1"] = [FAILED]
    await later(gw)
    assert (await other(gw)).endswith(NEWS) and (await asks(gw))[0]["outcome"] == "not done"


@run
async def test_it_may_ask_for_a_verified_user(tmp_path, monkeypatch):
    """The user's token comes with this call, and comes with the question too."""
    more = {
        "subject": subject_config({"dir": tmp_path})["subject"],
        "agents": [{"token": "env:ARCHIVE_A", "credential_id": "a", "actor": ACTOR}],
    }
    gw, _ = shop(tmp_path, monkeypatch, {TOOL: {"subject": "verified"}}, **more)
    for headers, point in (({}, POINT_NOT_NOW), ({"X-Subject-Token": token("ayse")}, POINT)):
        a = await gw.call("list_badges", FLOOR, {**over_http(), **headers})
        assert a.headers["x-agentrel-note"].endswith(point)


@run
async def test_nobody_knows_how_often_it_has_asked(tmp_path, monkeypatch):
    """The session cannot be read, so a limit cannot be kept, and the call would be refused."""
    gw, archive = shop(tmp_path, monkeypatch, {TOOL: ONCE})
    await start(gw)
    (kept,) = (tmp_path / "spool" / "sessions").glob("*.json")
    kept.write_text("{")
    gw = again(tmp_path, archive)
    assert POINT_NOT_NOW in text(await start(gw))
    async with agent(gw) as c:
        assert "session_state" in text(await c.call_tool(TOOL, {}))


@run
async def test_another_copy_knows_that_the_limit_is_used_up(tmp_path, monkeypatch):
    gw, archive = shop(tmp_path, monkeypatch, {TOOL: ONCE})
    await start(gw)
    await asks(gw)
    archive.work["w-1"] = [FAILED]
    await later(gw)
    assert (await other(again(tmp_path, archive))).endswith(NEWS_NOT_NOW)


@run
async def test_what_ended_without_a_word_was_heard_too(tmp_path, monkeypatch):
    gw, archive = shop(tmp_path, monkeypatch)
    await start(gw)
    archive.work["w-1"] = ["cancelled"]
    await later(gw)
    assert NEWS in await other(gw)
    assert "result" not in (await asks(gw))[0]
    assert NEWS not in await other(again(tmp_path, archive))


@run
async def test_what_the_gateway_says_of_the_call_itself_is_not_lost(tmp_path, monkeypatch):
    gw, archive = shop(tmp_path, monkeypatch)
    await start(gw, {"floor": "1"})
    archive.work["w-1"] = [FAILED]
    await later(gw)
    archive.work["w-1"] = ["working"]
    assert text(await start(gw, {"floor": "2"})) == f"{SAY_STARTED} {POINT} {NEWS}"


@pytest.mark.parametrize("away", [False, True])
@run
async def test_what_changes_while_the_agent_is_told_is_not_heard(tmp_path, monkeypatch, away):
    """It is told what was known when it asked. What came meanwhile is still to be heard, also if it could not
    be written down."""
    from agentrel_gateway.remembered import StateUnavailable

    gw, archive = shop(tmp_path, monkeypatch)
    await start(gw)
    (e,) = gw.unresolved.all()
    archive.work["w-1"] = [ended({"error": "no paper"}, error=True)]
    await later(gw)
    at, turn = gw.mcp_tools["list_badges"][0], gw.store.turn
    real = at.task

    def gone(*_: Any) -> Any:
        raise StateUnavailable("away")

    async def fetch(*a: Any) -> Any:  # its result
        gw.store.turn = gone if away else turn  # type: ignore
        await gw.earlier.became(e, "not_done", "It is half done.")
        gw.store.turn = turn  # type: ignore
        return await real(*a)

    at.task = fetch  # type: ignore
    assert "half done" not in (await asks(gw))[0]["says"]
    at.task = real  # type: ignore
    assert NEWS in await other(gw)
    assert (await asks(gw))[0]["says"] == "It is half done." and NEWS not in await other(gw)


@pytest.mark.parametrize("before", [False, True])
@run
async def test_without_the_tool_nobody_is_sent_to_it(tmp_path, monkeypatch, before):
    """Also if the policy had it when the work began."""
    gw, archive = shop(tmp_path, monkeypatch) if before else office(tmp_path, monkeypatch)
    archive.starts, archive.work["w-1"] = SLOW, ["working"]
    await start(gw)
    archive.work["w-1"] = [FAILED]
    await later(gw)
    if before:
        gw, _ = office(tmp_path, monkeypatch, archive)
    assert NEWS not in await other(gw)


@run
async def test_what_ended_while_the_agent_was_asking_is_said_with_the_next_answer(tmp_path, monkeypatch):
    """Two orders. One is over and heard of, and then the other ends."""
    gw, archive = shop(tmp_path, monkeypatch)
    await start(gw, {"floor": "1"})
    await start(gw, {"floor": "2"})
    one, two = gw.unresolved.all()
    archive.work["w-1"] = [FAILED]
    await gw._reconcile_one(one)
    assert sorted(c["outcome"] for c in await asks(gw)) == ["not done", "not known yet"]
    assert NEWS not in await other(gw)
    await gw._reconcile_one(two)
    assert (await other(gw)).endswith(NEWS)


@pytest.mark.parametrize("asked_at", [0, 1])
@run
async def test_copies_know_what_the_agent_has_heard(tmp_path, monkeypatch, asked_at):
    monkeypatch.setenv("ARCHIVE_USER", "a-key-for-the-users-of-the-archive-0123")
    both = {"shared_dir": str(tmp_path / "shared"), "user_key": "env:ARCHIVE_USER"}
    one, archive = shop(tmp_path / "1", monkeypatch, **both)
    two, _ = office(tmp_path / "2", monkeypatch, archive, ASKS, **both)
    await start(one)
    archive.work["w-1"] = [ended(READY)]
    await later(one)
    assert NEWS in await other(one) and NEWS in await other(two)
    await asks((one, two)[asked_at])
    assert NEWS not in await other(one) and NEWS not in await other(two)


@run
async def test_it_was_heard_before_it_could_be_written_down(tmp_path, monkeypatch):
    """The shared store was away when the work ended, and is back when the agent asks."""
    from agentrel_gateway.remembered import StateUnavailable

    gw, archive = shop(tmp_path, monkeypatch)
    await start(gw)
    archive.work["w-1"] = [ended(READY)]
    real = gw.store.turn

    def away(*_: Any) -> Any:
        raise StateUnavailable("away")

    gw.store.turn = away  # type: ignore
    await later(gw)
    gw.store.turn = real  # type: ignore
    assert (await other(gw)).endswith(NEWS)
    assert (await asks(gw))[0]["outcome"] == "done" and NEWS not in await other(gw)
    await gw.reconcile()
    assert gw.earlier.mine == {} and NEWS not in await other(again(tmp_path, archive))


# ------------------------------------------------------------------ restarts, copies, a session that was idle


@pytest.mark.parametrize("ends", ["before", "after"])
@run
async def test_a_restart_forgets_nothing(tmp_path, monkeypatch, ends):
    gw, archive = shop(tmp_path, monkeypatch)
    await start(gw)
    archive.work["w-1"] = [ended(READY)]
    if ends == "before":
        await later(gw)
    gw = again(tmp_path, archive)
    (c,) = await asks(gw)
    assert c["outcome"] == "done" and c["result"] == READY and c["arguments"] == FLOOR
    assert len(signed(gw, "reconcile")) == 1


@pytest.mark.parametrize("record", [True, False])
@run
async def test_a_gateway_that_was_killed_in_the_middle_of_the_call(tmp_path, monkeypatch, record):
    look = {"list_badges": {"reconcile": RECORD}} if record else None
    gw, archive = shop(tmp_path, monkeypatch, tools=look, server={"timeout_s": 30})
    came, real = asyncio.Event(), archive.call

    async def call(ctx: Any, p: Any) -> Any:
        if p.name == "list_badges":
            came.set()
            await asyncio.sleep(30)
        return await real(ctx, p)

    archive.call = call  # type: ignore
    gw = again(tmp_path, archive)
    sent = asyncio.create_task(gw.call("list_badges", FLOOR, over_http()))
    await soon(came.wait())
    sent.cancel()
    with pytest.raises(asyncio.CancelledError):
        await sent
    archive.call = real  # type: ignore
    archive.list = {"id": "L-7", "state": "ready"}
    gw = again(tmp_path, archive)
    if not record:  # its agent got no answer at all
        assert NEWS in await other(gw)
    (c,) = await asks(gw)
    assert c["outcome"] == ("done" if record else "not known") and c["arguments"] == FLOOR


@run
async def test_the_session_was_idle_while_the_work_ran(tmp_path, monkeypatch):
    """It is forgotten after an hour. The work takes two."""
    gw, archive = shop(tmp_path, monkeypatch)
    await start(gw)
    at = time.monotonic() + 7200
    gw.clock = lambda: at
    await asks(gw, session="s-2")  # by this the first one is forgotten
    assert len(gw.sessions) == 1
    (c,) = await asks(gw)
    assert c["outcome"] == "not known yet"
    archive.work["w-1"] = [ended(READY)]
    at += 7200
    assert await later(gw) == ["committed"]
    assert (await asks(gw))[0]["outcome"] == "done"


@run
async def test_what_the_session_did_cannot_be_read(tmp_path, monkeypatch):
    """Then the list can have holes, and it says so."""
    gw, archive = shop(tmp_path, monkeypatch)
    await start(gw)
    archive.work["w-1"] = [ended(READY)]
    await later(gw)
    (kept,) = (tmp_path / "spool" / "sessions").glob("*.json")
    kept.write_text("{")
    gw = again(tmp_path, archive)
    async with agent(gw) as c:
        r = await c.call_tool(TOOL, {})
    assert r.structured_content["calls"] == [] and earlier.SAY_LOST in r.structured_content["says"]


@run
async def test_work_that_goes_on_does_not_keep_a_session_alive(tmp_path, monkeypatch):
    gw, archive = shop(tmp_path, monkeypatch)
    await start(gw)
    (session,) = gw.sessions.values()
    used = session.used
    for _ in range(2):
        assert await later(gw) == []
    assert len(archive.looks) == 2 and session.used == used


@pytest.mark.parametrize("ends", ["before", "after"])
@run
async def test_another_copy_of_the_gateway_is_asked(tmp_path, monkeypatch, ends):
    monkeypatch.setenv("ARCHIVE_USER", "a-key-for-the-users-of-the-archive-0123")
    both = {"shared_dir": str(tmp_path / "shared"), "user_key": "env:ARCHIVE_USER"}
    one, archive = shop(tmp_path / "1", monkeypatch, **both)
    two, _ = office(tmp_path / "2", monkeypatch, archive, ASKS, **both)
    await start(one)
    archive.work["w-1"] = [ended(READY)]
    if ends == "after":  # the second one does not have the call: it can only say what is written down
        a_minute_later(two)
        assert [c["outcome"] for c in await asks(two)] == ["not known yet"]
    assert await later(one) == ["committed"]
    (c,) = await asks(two)
    assert c["outcome"] == "done" and c["result"] == READY
    assert signed(two, "reconcile") == [] and (await asks(one))[0]["outcome"] == "done"


@run
async def test_what_could_not_be_written_down_is_written_later(tmp_path, monkeypatch):
    """The shared store was away when the work ended."""
    from agentrel_gateway.remembered import StateUnavailable

    monkeypatch.setenv("ARCHIVE_USER", "a-key-for-the-users-of-the-archive-0123")
    both = {"shared_dir": str(tmp_path / "shared"), "user_key": "env:ARCHIVE_USER"}
    one, archive = shop(tmp_path / "1", monkeypatch, **both)
    two, _ = office(tmp_path / "2", monkeypatch, archive, ASKS, **both)
    await start(one)
    archive.work["w-1"] = [ended(READY)]
    real = one.store.turn

    def away(*_: Any) -> Any:
        raise StateUnavailable("away")

    one.store.turn = away  # type: ignore
    assert await later(one) == ["committed"]
    one.store.turn = real  # type: ignore
    assert (await asks(two))[0]["outcome"] == "not known yet"
    await one.reconcile()
    assert (await asks(two))[0]["outcome"] == "done" and one.earlier.mine == {}


# ------------------------------------------------------------------ at the same time, and too much


@pytest.mark.parametrize("first", ["the round", "a question"])
@run
async def test_the_round_and_two_questions_at_once_sign_it_once(tmp_path, monkeypatch, first):
    """Who is first asks the server. The others wait for that, or leave it alone: a round that comes while an
    agent's question is asking has nothing to do, and does not wait."""
    gw, archive = patient(tmp_path, monkeypatch)
    await start(gw)
    archive.work["w-1"] = [ended(READY)]
    real, looks_now, may_look = archive.look, asyncio.Event(), asyncio.Event()

    async def held(ctx: Any, p: Any) -> Any:
        looks_now.set()
        await soon(may_look.wait())
        return await real(ctx, p)

    archive.look = held  # type: ignore
    gw = again(tmp_path, archive)
    lock, came, both_asked = gw.earlier.lock, [], asyncio.Event()

    def seen(call: str) -> asyncio.Lock:
        came.append(call)
        if len(came) == (3 if first == "the round" else 2):
            both_asked.set()
        return lock(call)

    gw.earlier.lock = seen  # type: ignore
    begun = asyncio.create_task(gw.reconcile() if first == "the round" else asks(gw))
    await soon(looks_now.wait())
    questions = [asyncio.create_task(asks(gw)) for _ in range(2 if first == "the round" else 1)]
    await soon(both_asked.wait())
    if first == "a question":
        assert await soon(gw.reconcile()) == {"committed": 0, "not_committed": 0, "undecided": 1}
        questions.append(begun)
    may_look.set()
    heard = await asyncio.gather(*questions)
    await begun
    assert [c["outcome"] for calls in heard for c in calls] == ["done", "done"]
    assert len(signed(gw, "reconcile")) == 1 and len(archive.looks) == 3  # one look, and two for the result


@run
async def test_a_question_waits_for_the_round_that_begins_to_look_at_that_moment(tmp_path, monkeypatch):
    """The agent heard "not finished when it was last asked" of work that had ended, while the round was
    asking for it: the round had begun between the two steps of the question."""
    gw, archive = patient(tmp_path, monkeypatch)
    await start(gw)
    archive.work["w-1"] = [ended(READY)]
    real, looks_now, may_look = archive.look, asyncio.Event(), asyncio.Event()

    async def held(ctx: Any, p: Any) -> Any:
        looks_now.set()
        await soon(may_look.wait())
        return await real(ctx, p)

    archive.look = held  # type: ignore
    gw = again(tmp_path, archive)
    (call,), get, loop = gw.earlier.mine, gw.unresolved.get, asyncio.get_running_loop()
    reads, may_read = asyncio.Event(), threading.Event()

    def entry(call: str) -> Any:
        if not reads.is_set():  # the question, and not the round
            loop.call_soon_threadsafe(reads.set)
            assert may_read.wait(WAIT_S)
        return get(call)

    monkeypatch.setattr(gw.unresolved, "get", entry)
    question = asyncio.create_task(asks(gw))
    await soon(reads.wait())
    first = gw.earlier.lock(call).locked()  # then the round has to wait for the question
    the_round = asyncio.create_task(gw.reconcile())
    if not first:
        await soon(looks_now.wait())
    may_read.set()
    if first:
        await soon(looks_now.wait())
    may_look.set()
    ((c,), _) = await asyncio.gather(question, the_round)
    assert (c["outcome"], c.get("result")) == ("done", READY)
    assert len(signed(gw, "reconcile")) == 1


@run
async def test_whoever_waited_for_the_other_does_not_sign_it_again(tmp_path, monkeypatch):
    """Both have read the entry while it was open."""
    gw, archive = shop(tmp_path, monkeypatch)
    await start(gw)
    archive.work["w-1"] = [ended(READY)]
    (e,) = gw.unresolved.all()
    found = await asyncio.gather(*(gw._reconcile_one({**e}) for _ in range(3)))
    assert len([x for x in found if x]) == 1 == len(signed(gw, "reconcile"))


@run
async def test_a_look_that_takes_too_long_does_not_hold_the_agent(tmp_path, monkeypatch):
    """And it is not cut off: what it finds is signed."""
    monkeypatch.setattr(earlier, "LOOK_S", 0.2)
    gw, archive = shop(tmp_path, monkeypatch, server={"timeout_s": 5})
    await start(gw)
    archive.work["w-1"] = [ended(READY)]
    real, on = archive.look, asyncio.Event()

    async def slow(ctx: Any, p: Any) -> Any:
        await soon(on.wait())
        return await real(ctx, p)

    archive.look = slow  # type: ignore
    gw = again(tmp_path, archive)
    began = time.monotonic()
    assert (await asks(gw))[0]["outcome"] == "not known yet" and time.monotonic() - began < 1
    on.set()
    while gw.earlier.at_work:
        await asyncio.sleep(0.01)
    assert len(signed(gw, "reconcile")) == 1 and (await asks(gw))[0]["outcome"] == "done"


@run
async def test_the_list_of_a_session_has_an_end(tmp_path, monkeypatch):
    """What is over goes first, or work that still runs would be lost behind it."""
    monkeypatch.setattr(earlier, "KEPT", 2)
    gw, archive = shop(tmp_path, monkeypatch)
    await start(gw, {"floor": "1"})
    await start(gw, {"floor": "2"})
    archive.starts, archive.work["w-1"] = SLOW, ["cancelled"]
    a_minute_later(gw)
    assert [c["outcome"] for c in await asks(gw)] == ["not done"] * 2
    gw = again(tmp_path, archive)  # so that only what is written down counts
    archive.work["w-1"] = ["working"]
    await start(gw, {"floor": "3"})
    await start(gw, {"floor": "4"})
    archive.work["w-1"] = ["cancelled"]
    (last,) = [e for e in gw.unresolved.all() if e["preview"] == {"floor": "4"}]
    await gw._reconcile_one(last)
    await start(gw, {"floor": "5"})
    (session,) = gw.sessions.values()
    kept = [(n["args"]["floor"], n["state"]) for n in session.guard.later.values()]
    assert kept == [("3", "open"), ("5", "open")]
