"""The user says no to what a tool asks, and the tool answers that with work that ends later (ADR-0069). Its
end says "completed" after a no as it does after a yes, and nobody may hear "done" for it."""

import time
from typing import Any

import mcp_types as types
import pytest
from agentrel_gateway.earlier import SAY_NOBODY, SAY_NOT_SEEN
from agentrel_gateway.mcp_client import Offer
from agentrel_gateway.service import SAY_DECLINED, SAY_STARTED, ToolGateway

from tests.unit.archive import Archive, User, again, agent, ended, office, task, text
from tests.unit.test_gateway import run
from tests.unit.test_gateway_earlier_calls import ASKS, asks
from tests.unit.test_gateway_tasks import later

OPS = {"team": "ops"}
GONE = {"tool": "lookup_folders", "args": {"team": "team"}, "found": "gone", "settle_s": 0}
LEFT = {**GONE, "found": "folders", "status": {"field": "folders.left", "done": ["0"], "failed": ["40"]}}
SHOWS = {"field": "status", "done": ["deleted"], "failed": ["kept"]}
NO = pytest.mark.parametrize("no", ["decline", "cancel"])
RESTART = pytest.mark.parametrize("restart", [False, True])


def slow(tmp_path, monkeypatch, tool: dict[str, Any] | None = None, **kw: Any) -> tuple[ToolGateway, Archive]:
    tools = {"delete_folders": tool or {}}
    gw, archive = office(tmp_path, monkeypatch, policy={**ASKS, **kw.pop("policy", {})}, tools=tools, **kw)
    archive.slow, archive.work["w-1"] = True, ["working"]
    return gw, archive


async def deletes(gw: ToolGateway, answer: Any, args: dict[str, Any] = OPS) -> str:
    async with agent(gw, User(answer)) as c:
        return text(await c.call_tool("delete_folders", args))


def over(archive: Archive) -> None:
    archive.work["w-1"] = [archive.end]


# ------------------------------------------------------------------ nobody else can say it


@NO
@RESTART
@run
async def test_after_a_no_completed_is_not_done(tmp_path, monkeypatch, no, restart):
    """The archive keeps its folders, and says "completed" of having done so."""
    gw, archive = slow(tmp_path, monkeypatch)
    assert SAY_STARTED in await deletes(gw, no)
    if restart:
        gw = again(tmp_path, archive)
    over(archive)
    assert await later(gw) == [] and archive.deleted == [] and gw.unresolved.count() == 0
    (call,) = await asks(gw)
    assert (call["outcome"], call["says"]) == ("not known", SAY_DECLINED)
    assert call["result"] == {"status": "kept"}  # the model can read what this gateway cannot


@NO
@run
async def test_the_gateway_was_killed_before_it_could_answer(tmp_path, monkeypatch, no):
    """Only the intent has the number of the work then, and the no has to be there too."""
    gw, archive = slow(tmp_path, monkeypatch)

    async def killed(*_: Any) -> None:
        raise SystemExit("killed")

    gw._wait_for = killed  # type: ignore[method-assign]
    with pytest.raises(BaseException):  # noqa: B017, PT011 - it comes out of the client's task group
        await deletes(gw, no)
    gw = again(tmp_path, archive)
    assert gw.recovered == 1
    over(archive)
    assert await later(gw) == []
    (call,) = await asks(gw)
    assert (call["outcome"], call["says"]) == ("not known", SAY_DECLINED)


@RESTART
@run
async def test_after_a_yes_completed_is_done(tmp_path, monkeypatch, restart):
    gw, archive = slow(tmp_path, monkeypatch)
    await deletes(gw, "accept")
    if restart:
        gw = again(tmp_path, archive)
    over(archive)
    assert await later(gw) == ["committed"] and archive.deleted == ["ops"]
    (call,) = await asks(gw)
    assert (call["outcome"], call["result"]) == ("done", {"status": "deleted"})


@run
async def test_a_no_says_nothing_of_the_next_call(tmp_path, monkeypatch):
    gw, archive = slow(tmp_path, monkeypatch)
    await deletes(gw, "decline")
    over(archive)
    await later(gw)
    archive.work["w-1"] = ["working"]
    await deletes(gw, "accept")
    over(archive)
    assert await later(gw) == ["committed"]


@pytest.mark.parametrize("answer", ["accept", "decline"])
@pytest.mark.parametrize("record", [False, True])
@run
async def test_the_server_has_forgotten_the_work(tmp_path, monkeypatch, answer, record):
    """Then there is no answer that the agent could be pointed to. After a yes a record that does not have
    the work decides nothing: the tool had said that it would do it."""
    gw, archive = slow(tmp_path, monkeypatch, {"reconcile": GONE} if record else {})
    await deletes(gw, answer)
    del archive.work["w-1"]
    asked = record and answer == "decline"
    assert await later(gw) == (["not_committed"] if asked else [])
    (call,) = await asks(gw)
    assert (call["outcome"], call["says"] == SAY_NOBODY) == ("not done" if asked else "not known", not asked)


@pytest.mark.parametrize(
    ("actions", "no"),
    [
        (["accept"], False),
        (["accept", "accept"], False),
        (["accept", "decline"], True),
        (["cancel", "accept"], True),
        ([], False),
    ],
)
def test_one_no_among_several_answers_is_a_no(actions, no):
    given = {str(i): types.ElicitResult(action=a) for i, a in enumerate(actions)}
    assert Offer(responses=given).said_no is no


@pytest.mark.parametrize("end", [task("cancelled"), ended({"why": "no"}, error=True)])
@run
async def test_work_that_failed_after_a_no_is_not_done(tmp_path, monkeypatch, end):
    gw, archive = slow(tmp_path, monkeypatch)
    await deletes(gw, "decline")
    archive.work["w-1"] = [end]
    assert await later(gw) == ["not_committed"]


# ------------------------------------------------------------------ there is a record


@pytest.mark.parametrize("look", [GONE, LEFT], ids=["found", "status"])
@pytest.mark.parametrize("did_it", [False, True])
@RESTART
@run
async def test_the_record_is_asked(tmp_path, monkeypatch, look, did_it, restart):
    """Also one that only tells whether the work is there. A tool that does it in spite of a no is seen."""
    gw, archive = slow(tmp_path, monkeypatch, {"reconcile": look})
    await deletes(gw, "decline")
    if did_it:
        archive.gone("ops")
    if restart:
        gw = again(tmp_path, archive)
    over(archive)
    assert await later(gw) == ["committed" if did_it else "not_committed"]
    (call,) = await asks(gw)
    assert call["outcome"] == ("done" if did_it else "not done") and "lookup_folders" in call["says"]
    assert did_it or "result" not in call  # a good answer beside "not done" would be taken for a yes


@run
async def test_a_record_can_be_behind_work_that_has_just_ended(tmp_path, monkeypatch):
    """The work took an hour. It is from its end that the record has its time."""
    gw, archive = slow(tmp_path, monkeypatch, {"reconcile": {**GONE, "settle_s": 60}})
    await deletes(gw, "decline")
    began = time.time()
    monkeypatch.setattr(time, "time", lambda: began + 3600)
    over(archive)
    assert await later(gw) == []
    assert [(c["outcome"], c["says"]) for c in await asks(gw)] == [("not known yet", SAY_NOT_SEEN)]
    monkeypatch.setattr(time, "time", lambda: began + 3661)
    assert await later(gw) == ["not_committed"]


@run
async def test_a_record_that_cannot_be_asked_for_this_call(tmp_path, monkeypatch):
    """The number to ask by is in the answer of the work, and one that was not done has none."""
    by = {"tool": "lookup_folders", "args_from_answer": {"team": "job.id"}, "found": "folders"}
    look = {**by, "settle_s": 0, "status": LEFT["status"]}
    gw, archive = slow(tmp_path, monkeypatch, {"reconcile": look})
    await deletes(gw, "decline")
    over(archive)
    assert await later(gw) == [] and gw.unresolved.count() == 0
    assert [(c["outcome"], c["says"]) for c in await asks(gw)] == [("not known", SAY_DECLINED)]


@run
async def test_the_call_had_no_value_to_look_it_up_by(tmp_path, monkeypatch):
    look = {**GONE, "args": {"team": "key"}}
    gw, archive = slow(tmp_path, monkeypatch, {"reconcile": look})
    await deletes(gw, "decline")
    over(archive)
    assert await later(gw) == [] and gw.unresolved.count() == 0
    assert [(c["outcome"], c["says"]) for c in await asks(gw)] == [("not known", SAY_DECLINED)]


@pytest.mark.parametrize("did_it", [False, True])
@run
async def test_what_was_not_done_is_given_back(tmp_path, monkeypatch, did_it):
    """A total of one deletion a day. The user's no may not use it up, once the record shows that."""
    totals = {"deletions": {"of": {"delete_folders": "calls"}, "per": "day", "max": 1}}
    gw, archive = slow(tmp_path, monkeypatch, {"reconcile": GONE}, totals=totals)
    await deletes(gw, "decline")
    if did_it:
        archive.gone("ops")
    over(archive)
    await later(gw)
    archive.work["w-1"] = ["working"]
    assert ("total:deletions" in await deletes(gw, "accept")) is did_it


# ------------------------------------------------------------------ tools that say what they did


@pytest.mark.parametrize("answer", ["accept", "decline"])
@pytest.mark.parametrize("kind", ["answer", "decides"])
@run
async def test_a_tool_that_shows_it_is_read_as_before(tmp_path, monkeypatch, answer, kind):
    how = {"answer": {"answer": SHOWS}, "decides": {"reconcile": {**LEFT, "decides": True}}}[kind]
    gw, archive = slow(tmp_path, monkeypatch, how)
    await deletes(gw, answer)
    over(archive)
    assert await later(gw) == ["committed" if answer == "accept" else "not_committed"]


@run
async def test_a_record_that_decides_and_does_not_have_it_yet(tmp_path, monkeypatch):
    """It stays open after a no as it does after a yes: whoever says `decides` has said how it is read."""
    decides = {**GONE, "status": {"field": "gone", "done": ["ops"]}, "decides": True}
    gw, archive = slow(tmp_path, monkeypatch, {"reconcile": decides})
    await deletes(gw, "decline")
    over(archive)
    assert await later(gw) == [] and gw.unresolved.count() == 1
    archive.gone("ops")
    assert await later(gw) == ["committed"]


@run
async def test_an_answer_that_is_read_and_shows_nothing(tmp_path, monkeypatch):
    gw, archive = slow(tmp_path, monkeypatch, {"answer": {"field": "deleted", "done": ["ops"]}})
    await deletes(gw, "decline")
    over(archive)
    assert await later(gw) == []
    (call,) = await asks(gw)
    assert (call["outcome"], call["says"]) == ("not known", SAY_NOBODY) and "result" not in call
