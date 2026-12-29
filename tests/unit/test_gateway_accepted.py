"""A tool that answers "accepted" and does the work later (ADR-0051): the gateway asks the system of record
until the work is done or has failed, and signs which of the two it was."""

import asyncio
import json
import logging
import time

import httpx
import pytest
import yaml
from agentrel_gateway import service
from agentrel_gateway.config import ConfigError

from tests.unit.test_gateway import AUTH, CONFIG, call, chain_ok, receipts, run
from tests.unit.test_gateway_already_done import error, with_status
from tests.unit.test_gateway_mcp import agent, env, helpdesk, make  # noqa: F401 - fixtures
from tests.unit.test_gateway_refresh import FRESH, elsewhere, last, refund, start

NOTHING = {"committed": 0, "not_committed": 0, "undecided": 0}


class Bank:
    """Takes refunds and pays them out later. `answer` is what it says at once; `status` how far it is."""

    def __init__(self, gw, answer: httpx.Response):
        self.answer, self.status, self.visible = answer, "pending", True
        self.taken: list[str] = []
        self.asked: list[str] = []
        self.delay = 0.0
        self.now = self.most = 0
        inner, bank = gw.upstream_transport.inner, self

        class Wire(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request):
                if request.url.path != "/tools/refunds":
                    return await inner.handle_async_request(request)
                if request.method == "POST":
                    bank.taken.append(json.loads(await request.aread())["idempotency_key"])
                    a = bank.answer
                    return httpx.Response(a.status_code, content=a.content, headers=a.headers)
                return await bank.look(request.url.params.get("idempotency_key"))

        gw.upstream_transport.inner = Wire()

    async def look(self, key: str | None) -> httpx.Response:
        self.asked.append(key or "")
        self.now += 1
        self.most = max(self.most, self.now)
        await asyncio.sleep(self.delay)
        self.now -= 1
        found = [k for k in self.taken if key in (None, k)] if self.visible else []
        return httpx.Response(
            200, json={"refunds": [{"id": f"RF-{k}", "status": self.status} for k in found]}
        )


def later(code: int = 202, /, **body) -> httpx.Response:
    return httpx.Response(code, json=body or {"status": "pending"})


async def accepted(env, sid: str, answer: httpx.Response | None = None, tools=None, **kw):  # noqa: F811
    gw, _ = make(env, tools=tools or with_status(), **kw)
    await start(gw, sid)
    bank = Bank(gw, answer or later())
    a = await call(gw, sid, "execute_refund", refund())
    return gw, bank, a


def says_done(*done: str, field: str = "status") -> dict:
    tools = with_status()
    tools["execute_refund"]["answer"] = {"field": field, "done": list(done)}
    return tools


def tomorrow(monkeypatch, seconds: float = 86_400) -> None:
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + seconds)


# ------------------------------------------------------------------ what becomes of it


@pytest.mark.parametrize(("status", "outcome"), [("completed", "committed"), ("failed", "not_committed")])
@run
async def test_what_became_of_accepted_work_is_signed(env, monkeypatch, status, outcome):  # noqa: F811
    gw, bank, a = await accepted(env, "acc-1")
    assert a.status == 202 and json.loads(a.body) == {
        "status": "pending"
    }  # the agent hears what the tool said
    first = last(gw)
    assert first["upstream"]["status"] == 202 and first["upstream"]["unknown"] is True
    assert first["decision"] == "ALLOW" and "has not said that it is done" in first["reason"]
    assert gw.health()["unresolved"] == 1

    assert await gw.reconcile() == {**NOTHING, "undecided": 1}  # the record is there, and is no yes
    bank.status = status
    tomorrow(monkeypatch)
    assert await gw.reconcile() == {**NOTHING, outcome: 1}
    rec = last(gw)
    assert (rec["kind"], rec["outcome"], rec["reconciles"]) == ("reconcile", outcome, first["receipt_id"])
    assert gw.health()["unresolved"] == 0 and await gw.reconcile() == NOTHING
    chain_ok(gw)


@run
async def test_that_there_is_no_trace_of_accepted_work_is_no_no(env, monkeypatch):  # noqa: F811
    """A queue can be slow. After a lost answer it is a no once `settle_s` has passed."""
    gw, bank, _ = await accepted(env, "acc-2")
    bank.visible = False
    tomorrow(monkeypatch)
    assert await gw.reconcile() == {**NOTHING, "undecided": 1}


@pytest.mark.parametrize(
    "status",
    [
        "requires_action",
        "COMPLETED",
        "complete",
        "",
        None,
        ["requires_action"],
        {"code": "completed"},
        1,
        True,
    ],
)
@run
async def test_a_state_nobody_named_is_left_open(env, status):  # noqa: F811
    """A new state of the API, other letters, or a state that is not text: asked again, and never guessed."""
    gw, bank, _ = await accepted(env, "acc-19")
    bank.status = status
    assert await gw.reconcile() == {**NOTHING, "undecided": 1} and gw.health()["unresolved"] == 1


@pytest.mark.parametrize(("said", "outcome"), [(True, "committed"), (False, None), (3, "not_committed")])
@run
async def test_a_state_can_be_a_yes_or_no_or_a_number(env, said, outcome):  # noqa: F811
    """`done: true` of a Google-style operation; a configuration has only text."""
    tools = with_status()
    tools["execute_refund"]["reconcile"]["status"].update(done=["true"], failed=["3"])
    gw, bank, _ = await accepted(env, "acc-20", tools=tools)
    bank.status = said
    assert await gw.reconcile() == {**NOTHING, outcome or "undecided": 1}


@run
async def test_the_record_of_the_work_is_deleted_before_it_was_decided(env, monkeypatch):  # noqa: F811
    """An API keeps a finished job for some days. Gone is not failed."""
    gw, bank, _ = await accepted(env, "acc-21")
    assert (await gw.reconcile())["undecided"] == 1
    bank.visible = False
    tomorrow(monkeypatch, 40 * 86_400)
    assert await gw.reconcile() == {**NOTHING, "undecided": 1}


@pytest.mark.parametrize(
    "broken",
    [
        lambda: httpx.Response(500, json={"refunds": []}),
        lambda: httpx.Response(429, headers={"retry-after": "3600"}),
        lambda: httpx.Response(200, text="<html>be right back</html>"),
        lambda: httpx.Response(200, json={"refunds": [{"id": "RF-1"}]}),
        lambda: httpx.Response(200, json=[]),
        lambda: httpx.Response(202, json={"refunds": [{"id": "RF-1", "status": "pending"}]}),
    ],
)
@run
async def test_a_lookup_that_says_nothing_decides_nothing(env, monkeypatch, broken):  # noqa: F811
    gw, bank, _ = await accepted(env, "acc-22")

    async def look(key):
        return broken()

    well, bank.look = bank.look, look
    tomorrow(monkeypatch)
    assert await gw.reconcile() == {**NOTHING, "undecided": 1}
    bank.look, bank.status = well, "completed"
    gw._looked.clear()
    assert await gw.reconcile() == {**NOTHING, "committed": 1}


@run
async def test_without_the_final_states_an_accepted_call_is_not_decided_by_its_record(env):  # noqa: F811
    """The `status` was taken out of the configuration while calls were open."""
    gw, bank, _ = await accepted(env, "acc-23")
    tools = with_status()
    del tools["execute_refund"]["reconcile"]["status"]
    gw2, _ = make(env, tools=tools)
    again = Bank(gw2, later())
    again.taken = bank.taken
    assert await gw2.reconcile() == {**NOTHING, "undecided": 1}


@run
async def test_what_became_of_it_is_never_signed_before_the_call(env):  # noqa: F811
    """Signing can take a moment (a vault), and the work can be done by then."""
    gw, _ = make(env, tools=with_status())
    await start(gw, "acc-26")
    bank = Bank(gw, later())
    bank.status = "completed"
    sign, rounds = gw._sign, []

    async def slow(body, session, rid):
        if "reconciles" not in body:
            rounds.append(await gw.reconcile())
        return await sign(body, session, rid)

    gw._sign = slow
    await call(gw, "acc-26", "execute_refund", refund())
    assert rounds == [{**NOTHING, "undecided": 1}] and gw.health()["unresolved"] == 1
    assert await gw.reconcile() == {**NOTHING, "committed": 1}
    chain_ok(gw)


@run
async def test_a_session_that_was_closed_meanwhile_changes_nothing(env):  # noqa: F811
    gw, bank, _ = await accepted(env, "acc-27")
    call_id = last(gw)["receipt_id"]
    assert (await gw.close("acc-27", AUTH)).status == 200
    bank.status = "completed"
    assert await gw.reconcile() == {**NOTHING, "committed": 1}
    assert last(gw)["reconciles"] == call_id
    chain_ok(gw)


@run
async def test_a_restart_goes_on_asking(env):  # noqa: F811
    gw, bank, _ = await accepted(env, "acc-3")
    gw2, _ = make(env, tools=with_status())
    again = Bank(gw2, later())
    again.taken, again.status = bank.taken, "completed"
    assert gw2.recovered == 0 and gw2.health()["unresolved"] == 1
    assert await gw2.reconcile() == {**NOTHING, "committed": 1}
    chain_ok(gw2)


@run
async def test_a_stop_before_the_receipt_does_not_forget_that_it_was_accepted(env, monkeypatch):  # noqa: F811
    gw, _ = make(env, tools=with_status())
    await start(gw, "acc-4")
    bank = Bank(gw, later())

    async def die(*a, **kw):
        raise SystemExit("killed")

    gw._sign = die
    with pytest.raises(SystemExit):
        await call(gw, "acc-4", "execute_refund", refund())
    gw2, _ = make(env, tools=with_status())
    assert gw2.recovered == 1 and gw2.health()["unresolved"] == 1
    again = Bank(gw2, later())
    again.taken, again.visible = bank.taken, False
    tomorrow(monkeypatch)
    # nothing there after `settle_s` would be a no for a lost answer
    assert await gw2.reconcile() == {**NOTHING, "undecided": 1}
    chain_ok(gw2)


# ------------------------------------------------------------------ which answers


@pytest.mark.parametrize(
    ("answer", "open_"),
    [
        (later(200, status="completed"), False),
        (later(200, status="pending"), True),
        (later(200, status="failed"), True),  # the system of record says what that means
        (later(200, state="completed"), True),  # the field was renamed
        (later(200, status=None), True),
        (later(200, status=["completed", "pending"]), True),
        (later(200, status=[]), True),
        (httpx.Response(200, content=b"OK"), True),
        (httpx.Response(204), True),
        (later(202, status="completed"), True),  # 202 means that it is not
        (later(422, status="pending"), False),  # refused: nothing goes on
        (later(500, status="pending"), False),
    ],
    ids=lambda x: str(x.status_code) + x.text if isinstance(x, httpx.Response) else "",
)
@run
async def test_the_answer_can_say_it_in_its_own_words(env, answer, open_):  # noqa: F811
    gw, _, a = await accepted(env, "acc-5", answer, says_done("completed"))
    assert a.status == (202 if open_ else answer.status_code)  # whatever the tool called it (ADR-0054)
    assert a.body == answer.content and last(gw)["upstream"]["status"] == answer.status_code
    assert bool(last(gw)["upstream"].get("unknown")) is open_
    assert gw.health()["unresolved"] == (1 if open_ else 0)


@run
async def test_without_it_only_202_means_later(env):  # noqa: F811
    gw, _, _ = await accepted(env, "acc-6", later(200, status="pending"))
    assert last(gw)["upstream"].get("unknown") in (None, False) and gw.health()["unresolved"] == 0


@run
async def test_an_answer_too_large_to_read_is_no_yes(env):  # noqa: F811
    big = later(200, status="completed", more="x" * 20_000)
    gw, _, a = await accepted(env, "acc-7", big, says_done("completed"), max_response_bytes=10_000)
    assert a.status == 502 and last(gw)["upstream"]["unknown"] is True and gw.health()["unresolved"] == 1


@pytest.mark.parametrize("reconcile", [True, False], ids=["no-status", "no-reconcile"])
@run
async def test_a_tool_that_cannot_be_followed_is_named_once(env, caplog, reconcile):  # noqa: F811
    caplog.set_level(logging.WARNING, "agentrel_gateway")
    tools = yaml.safe_load(CONFIG.read_text())["tools"]
    if not reconcile:
        del tools["execute_refund"]["reconcile"]
    gw, _, _ = await accepted(env, "acc-8", tools=tools)
    # without a `status`, a record that is there would mean done
    assert last(gw)["upstream"]["status"] == 202 and not last(gw)["upstream"].get("unknown")
    assert gw.health()["unresolved"] == 0
    await start(gw, "acc-8b")
    await call(gw, "acc-8b", "execute_refund", refund())
    said = [r.getMessage() for r in caplog.records if "accepted a call" in r.getMessage()]
    assert len(said) == 1 and said[0].startswith("execute_refund ")


@pytest.mark.parametrize(
    ("done", "open_"), [(["KB-1", "KB-2", "KB-3", "KB-4", "KB-5"], False), (["other"], True)]
)
@run
async def test_an_mcp_tool_says_it_in_its_result(env, done, open_):  # noqa: F811
    servers = yaml.safe_load(CONFIG.read_text())["mcp_servers"]
    servers["helpdesk"]["tools"]["search_knowledge_base"] = {
        "reconcile": {
            "tool": "find_refund",
            "args": {"idempotency_key": "query"},
            "found": "refunds",
            "status": {"field": "refunds.status", "done": ["completed"]},
        },
        "answer": {"field": "documents.id", "done": done},
    }
    gw, _ = make(env, mcp_servers=servers)
    await start(gw, "acc-9", look=False)
    bank = Bank(gw, later())
    a = await call(gw, "acc-9", "search_knowledge_base", {"query": "iade kosullari"})
    assert a.status == (202 if open_ else 200), a.body
    up = last(gw)["upstream"]
    assert (up["status"], bool(up.get("unknown"))) == (200, open_), a.body
    if open_:
        bank.taken, bank.status = ["iade kosullari"], "completed"
        gw._looked.clear()  # as if enough time had passed since it was looked up at once
        assert (await gw.reconcile())["committed"] == 1


def test_an_answer_needs_the_final_states_of_the_lookup(env):  # noqa: F811
    tools = says_done("completed")
    del tools["execute_refund"]["reconcile"]["status"]
    with pytest.raises((ConfigError, ValueError), match="with `answer`, reconcile needs `status`"):
        make(env, tools=tools)
    with pytest.raises((ConfigError, ValueError), match="done"):
        make(env, tools=says_done())


# ------------------------------------------------------------------ the agent asks again


@pytest.mark.parametrize(
    ("status", "visible", "heard"),
    [("pending", True, 403), ("completed", False, 403), ("completed", True, 202)],
    ids=["going-on", "no-trace", "done"],
)
@run
async def test_what_a_retry_hears(env, status, visible, heard):  # noqa: F811
    """Refunded elsewhere meanwhile, so the rule says no now. Only work that is done lets the retry through
    to the tool, which knows the key; the agent hears of the rest that it may have been done."""
    gw, bank, _ = await accepted(env, "acc-10", facts=FRESH)
    bank.status, bank.visible = status, visible
    await elsewhere("acc-10")
    a = await call(gw, "acc-10", "execute_refund", refund())
    assert a.status == heard
    if heard == 403:
        assert error(a)["rule"] != "already_done"
        assert error(a)["reason"].endswith("may have been carried out")


@run
async def test_that_it_was_done_is_not_forgotten(env):  # noqa: F811
    gw, bank, _ = await accepted(env, "acc-11", later(200, status="completed"), says_done("completed"))
    session = next(iter(gw.sessions.values()))
    assert session.carried_out == {"execute_refund:idem-0001": True}
    bank.answer = later()
    assert (await call(gw, "acc-11", "execute_refund", refund())).status == 202
    assert session.carried_out == {"execute_refund:idem-0001": True}


# ------------------------------------------------------------------ a lookup that names nothing


@pytest.mark.parametrize("key", [None, "", "  ", [], ["idem-0001"], {}, True])
def test_only_a_value_that_names_one_thing_is_looked_up(key):
    assert service._names_one(key) is False
    assert service._names_one("idem-0001") and service._names_one(0) and service._names_one(12.5)


@run
async def test_a_call_without_a_key_is_not_done_because_of_somebody_elses(env):  # noqa: F811
    """A route leaves out a query without a value, and the lookup then finds every refund there is."""
    gw, bank, _ = await accepted(env, "acc-12")
    bank.status = "completed"
    entry = gw.unresolved.all()[0]
    asked = len(bank.asked)
    for nothing in (None, "", []):
        gw.unresolved.add(entry["receipt_id"], {**entry, "args": {"idempotency_key": nothing}})
        gw._looked.clear()
        assert await gw.reconcile() == {**NOTHING, "undecided": 1}
    assert len(bank.asked) == asked


@pytest.mark.parametrize(("status", "blocks"), [(202, 2), (200, 1), (422, 1)])
@run
async def test_over_mcp_an_agent_hears_that_it_was_only_accepted(env, status, blocks):  # noqa: F811
    """MCP has no status codes: without a word about it, the answer reads like a success."""
    gw, _ = make(env, tools=with_status())
    await start(gw, "acc-28")
    Bank(gw, httpx.Response(status, json={"id": "RF-1", "amount": 1000.0}))
    async with agent(gw, "acc-28") as client:
        got = await client.call_tool("execute_refund", refund())
    assert json.loads(got.content[0].text) == got.structured_content == {"id": "RF-1", "amount": 1000.0}
    assert len(got.content) == blocks and bool(got.is_error) is (status == 422)
    if blocks == 2:
        assert "has not said that the work is done" in got.content[1].text


# ------------------------------------------------------------------ many of them


def listed(gw, n: int) -> list[str]:
    (entry,) = gw.unresolved.all()
    ids = [f"00000000-0000-4000-8000-{i:012d}" for i in range(n)]
    for i, rid in enumerate(ids):
        gw.unresolved.add(rid, {**entry, "receipt_id": rid, "args": {"idempotency_key": f"many-{i:04d}"}})
    gw.unresolved.remove(entry["receipt_id"])
    return ids


@run
async def test_many_are_looked_up_side_by_side_and_each_signed_once(env):  # noqa: F811
    gw, bank, _ = await accepted(env, "acc-13")
    ids = listed(gw, 40)
    bank.taken, bank.status, bank.delay = [f"many-{i:04d}" for i in range(40)], "completed", 0.01
    bank.asked.clear()
    assert await gw.reconcile() == {**NOTHING, "committed": 40}
    assert 1 < bank.most <= service.LOOKUPS and sorted(bank.asked) == sorted(bank.taken)
    signed = [r.payload["reconciles"] for r in receipts(gw) if r.payload.get("kind") == "reconcile"]
    assert sorted(signed) == ids and gw.health()["unresolved"] == 0
    chain_ok(gw)


@run
async def test_a_fault_with_one_is_not_silent_and_does_not_hold_up_the_others(env):  # noqa: F811
    gw, bank, _ = await accepted(env, "acc-17")
    ids = listed(gw, 12)
    bank.taken, bank.status = [f"many-{i:04d}" for i in range(12)], "completed"
    real = gw._look_up

    async def faulty(entry):
        if entry["receipt_id"] == ids[0]:
            raise RuntimeError("a fault of our own")
        return await real(entry)

    gw._look_up = faulty
    with pytest.raises(RuntimeError, match="of our own"):  # the background job logs it
        await gw.reconcile()
    assert gw.health()["unresolved"] == 1
    gw._look_up = real
    gw._looked.clear()
    assert (await gw.reconcile())["committed"] == 1


@run
async def test_nothing_more_is_asked_once_the_disk_is_full(env, monkeypatch):  # noqa: F811
    from agentrel_gateway.spool import SpoolError

    gw, bank, _ = await accepted(env, "acc-18")
    listed(gw, 40)
    bank.taken, bank.status = [f"many-{i:04d}" for i in range(40)], "completed"
    bank.asked.clear()

    def full(*a):
        raise SpoolError("no space left")

    monkeypatch.setattr(gw.spool, "write", full)
    assert (await gw.reconcile())["committed"] == 0
    assert gw.health()["status"] == "stopped" and gw.health()["unresolved"] == 40
    assert len(bank.asked) <= 2 * service.LOOKUPS


@run
async def test_a_file_that_cannot_be_read_does_not_hold_up_the_others(env, caplog):  # noqa: F811
    gw, bank, _ = await accepted(env, "acc-24")
    listed(gw, 3)
    bank.taken, bank.status = [f"many-{i:04d}" for i in range(3)], "completed"
    for i, text in enumerate(("", '{"receipt_id": "x"', "[1, 2]")):
        (gw.unresolved.dir / f"0000-{i}.json").write_text(text)
    with caplog.at_level(logging.ERROR):
        assert await gw.reconcile() == {**NOTHING, "committed": 3}
    assert sum("cannot read the unresolved call" in r.getMessage() for r in caplog.records) == 3
    assert gw.health()["unresolved"] == 3  # still counted, so that somebody looks


@run
async def test_a_clock_that_is_set_back_does_not_stop_the_asking(env, monkeypatch):  # noqa: F811
    gw, bank, _ = await accepted(env, "acc-25")
    assert (await gw.reconcile())["undecided"] == 1
    bank.status = "completed"
    tomorrow(monkeypatch, -3 * 86_400)
    assert await gw.reconcile() == {**NOTHING, "committed": 1}


@run
async def test_old_work_is_asked_for_less_often(env, monkeypatch):  # noqa: F811
    gw, bank, _ = await accepted(env, "acc-14")
    bank.asked.clear()
    real, now = time.time, 0.0
    monkeypatch.setattr(time, "time", lambda: real() + now)
    for _ in range(2880):  # a day, a round every 30 s
        now += 30
        assert await gw.reconcile() == {**NOTHING, "undecided": 1}
    assert 40 < len(bank.asked) < 100  # and not 2,880 times
    bank.status = "completed"
    now += 3600
    assert (await gw.reconcile())["committed"] == 1


@run
async def test_a_full_disk_while_it_is_listed_stops_the_gateway(env, monkeypatch):  # noqa: F811
    from agentrel_gateway.spool import SpoolError

    gw, _ = make(env, tools=with_status())
    await start(gw, "acc-15")
    Bank(gw, later())

    def full(*a):
        raise SpoolError("no space left")

    monkeypatch.setattr(gw.unresolved, "add", full)
    a = await call(gw, "acc-15", "execute_refund", refund())
    assert a.status == 503 and gw.health()["status"] == "stopped"


@run
async def test_a_call_the_policy_would_refuse_is_followed_too(env):  # noqa: F811
    """`log_only`: the policy says no, the call goes out all the same."""
    gw, bank, _ = await accepted(env, "acc-16", mode="log_only")
    a = await call(gw, "acc-16", "execute_refund", refund(4000.0, key="idem-0009"))
    assert a.status == 202 and last(gw)["decision"] != "ALLOW" and last(gw)["upstream"]["unknown"] is True
    assert gw.health()["unresolved"] == len(bank.taken) == 2
