"""ADR-0059: how much may be done within a period, whatever the number of sessions. By an office agent."""

import asyncio
import copy
import json
import time
from decimal import Decimal

import httpx
import pytest
from agentrel_gateway.spool import SpoolError
from agentrel_gateway.totals import PERIOD_S, SLOTS, Ledger, read
from agentrel_guardrails import ExecutionContext, GuardrailEngine, SessionState, load_policy
from agentrel_guardrails import receipts as rc

from tests.support.waits import soon
from tests.unit.office import POLICY, ask, last_receipt, office, on_disk
from tests.unit.test_gateway import run


def policy(**totals) -> dict:
    p = copy.deepcopy(POLICY)
    for name, change in totals.items():
        p["totals"][name] |= change
    return p


# ------------------------------------------------------------------ many sessions, one total


@run
async def test_a_hundred_small_conversations_have_one_total(tmp_path, monkeypatch):
    gw, shop = office(tmp_path, monkeypatch)
    said = [await ask(gw, f"s-{i}", "send_mail", to=f"p{i}@a.test", text="hi") for i in range(100)]
    assert said == ["ok"] * 10 + ["total:mails"] * 90 and shop.count("send_mail") == 10
    r = last_receipt(gw)
    assert r["decision"] == "BLOCK" and "at most 10 within the last day" in r["reason"]
    # what else it does is not stopped, and another total has its own count
    assert await ask(gw, "s-1", "delete_file", name="a") == "ok"


@run
async def test_what_counts_is_everybody_the_mail_goes_to(tmp_path, monkeypatch):
    gw, shop = office(tmp_path, monkeypatch)
    many = [f"p{i}@a.test" for i in range(6)]
    assert await ask(gw, "s-1", "send_mail", to=many, cc=["x@a.test"], bcc=["y@a.test"]) == "ok"  # 8
    assert await ask(gw, "s-2", "send_mail", to=many[:3]) == "total:mails"
    assert await ask(gw, "s-3", "send_mail", to=many[:2], cc=[]) == "ok"  # one that still fits goes out
    assert await ask(gw, "s-4", "send_mail", to="p@a.test") == "total:mails"
    assert shop.count("send_mail") == 2


@run
async def test_several_tools_and_agents_add_to_one_total(tmp_path, monkeypatch):
    gw, shop = office(tmp_path, monkeypatch)
    assert await ask(gw, "a", "delete_folder", files=3) == "ok"
    assert await ask(gw, "b", "delete_file", "cleaner", name="x") == "ok"
    assert await ask(gw, "c", "delete_folder", "cleaner", files=2) == "total:deletions"
    assert await ask(gw, "d", "delete_file", name="y") == "ok"
    assert await ask(gw, "e", "delete_file", name="z") == "total:deletions"
    assert await ask(gw, "f", "move", items=[{"quantity": 7.5}, {"quantity": "12.5"}]) == "ok"
    assert await ask(gw, "f", "move", items=[{"quantity": 0.0001}]) == "total:moved"
    assert await ask(gw, "f", "move", items=[{"quantity": 0}]) == "ok"  # nothing is not too much


@run
async def test_each_person_has_a_total_of_their_own(tmp_path, monkeypatch):
    gw, shop = office(tmp_path, monkeypatch)
    # whose it is comes from the system of record, and not from the agent
    assert await ask(gw, "a", "export_contacts", rows=1, person="ann") == "total:exports"
    assert "not established whose" in last_receipt(gw)["reason"]
    for session, person in (("a", "ann"), ("b", "bob"), ("a2", "ann")):
        await ask(gw, session, "whoami", person=person)
    assert await ask(gw, "a", "export_contacts", rows=60) == "ok"
    assert await ask(gw, "b", "export_contacts", rows=60) == "ok"
    assert await ask(gw, "a2", "export_contacts", rows=41) == "total:exports"
    assert await ask(gw, "a2", "export_contacts", rows=40) == "ok"
    text = on_disk(tmp_path) + "".join(p.name for p in tmp_path.rglob("totals/*"))
    assert "ann" not in text and "bob" not in text and "exports" not in text


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("send_mail", {"to": None}),
        ("send_mail", {"to": []}),  # to a tool, nobody can mean everybody
        ("send_mail", {"to": {"all": True}}),
        ("send_mail", {"to": ["a@a.test", None]}),
        ("send_mail", {"to": "a@a.test", "cc": None}),
        ("send_once", {"key": "k", "To": "a@a.test"}),
        ("delete_folder", {}),
        ("delete_folder", {"files": -3}),
        ("delete_folder", {"files": "all"}),
        ("delete_folder", {"files": True}),
        ("delete_folder", {"files": [1, 2]}),
        ("move", {"items": []}),
        ("move", {"items": [{"quantity": 1}, {"Quantity": 100}]}),
        ("move", {"items": [{"quantity": 5}, {"quantity": -5}]}),
        ("move", {"items": {"quantity": 1}}),
    ],
)
@run
async def test_a_call_that_does_not_say_how_much_does_not_go_out(tmp_path, monkeypatch, tool, args):
    gw, shop = office(tmp_path, monkeypatch)
    assert (await ask(gw, "s", tool, **args)).startswith("total:")
    assert "cannot tell how much" in last_receipt(gw)["reason"] and shop.done == []


# ------------------------------------------------------------------ time


@pytest.mark.parametrize("per", ["hour", "day", "week"])
def test_a_call_counts_for_the_whole_period_and_hardly_longer(per):
    long, part = PERIOD_S[per], PERIOD_S[per] / SLOTS
    for at in (0.0, part * 0.999, part * 7.5):
        led, start = Ledger(per), 1_798_502_400 + at
        led.add(start, Decimal(3))
        assert led.used(start) == led.used(start + long) == 3
        assert led.used(start + long + part) == 0


@run
async def test_midnight_is_no_new_start(tmp_path, monkeypatch):
    gw, shop = office(tmp_path, monkeypatch)
    now = [1_798_502_400 - 60.0]  # a minute before midnight, UTC
    gw.remembered.clock = lambda: now[0]
    people = [f"p{i}@a.test" for i in range(10)]
    assert await ask(gw, "s-1", "send_mail", to=people) == "ok"
    now[0] += 120
    assert await ask(gw, "s-2", "send_mail", to=people) == "total:mails"
    now[0] += 86400 - 121
    assert await ask(gw, "s-3", "send_mail", to=people) == "total:mails"
    now[0] += 600
    assert await ask(gw, "s-4", "send_mail", to=people) == "ok"
    now[0] -= 3 * 86400  # a clock that is set back forgets nothing
    assert await ask(gw, "s-5", "send_mail", to="p@a.test") == "total:mails"


def test_what_is_kept_does_not_grow_with_the_calls():
    led = Ledger("day")
    for i in range(20_000):
        led.add(1_798_502_400 + i * 30, Decimal("0.01"))
    assert len(led.slots) <= SLOTS + 1
    assert len(json.dumps(led.body())) < 8000
    assert read("day", led.body()) == led


# ------------------------------------------------------------------ after a stop


@run
async def test_a_restart_starts_nothing_anew(tmp_path, monkeypatch):
    gw, _ = office(tmp_path, monkeypatch)
    people = [f"p{i}@a.test" for i in range(9)]
    assert await ask(gw, "s-1", "send_mail", to=people) == "ok"
    await ask(gw, "s-1", "whoami", person="ann")
    assert await ask(gw, "s-1", "export_contacts", rows=100) == "ok"
    (tmp_path / "key").unlink()  # nor does a new signing key, of which customers were hashed with
    gw, _ = office(tmp_path, monkeypatch)
    assert await ask(gw, "s-2", "send_mail", to=people[:2]) == "total:mails"
    await ask(gw, "s-3", "whoami", person="ann")
    assert await ask(gw, "s-3", "export_contacts", rows=1) == "total:exports"


@pytest.mark.parametrize(
    "text", ["", "{", "[]", '{"slots": {"1": "x"}}', '{"slots": {"1": "-5"}}', '{"slots": 3}']
)
@run
async def test_a_total_that_cannot_be_read_is_not_an_empty_one(tmp_path, monkeypatch, text):
    gw, shop = office(tmp_path, monkeypatch)
    assert await ask(gw, "s-1", "send_mail", to="p@a.test") == "ok"
    [f] = (tmp_path / "spool" / "totals").glob("*.json")
    f.write_text(text)
    gw, shop = office(tmp_path, monkeypatch)
    assert await ask(gw, "s-2", "send_mail", to="p@a.test") == "total:mails"
    assert "cannot be read" in last_receipt(gw)["reason"] and shop.done == [] and f.read_text() == text
    assert await ask(gw, "s-2", "delete_file", name="a") == "ok"


@run
async def test_a_call_nobody_could_write_down_does_not_go_out(tmp_path, monkeypatch):
    gw, shop = office(tmp_path, monkeypatch)

    def full(*_):
        raise SpoolError("no space left")

    gw.remembered.keep_ledger = full
    assert await ask(gw, "s-1", "send_mail", to="p@a.test") == "gateway_stopped" and shop.done == []


# ------------------------------------------------------------------ what did not happen


def used(gw, name: str) -> str:
    return next(t["used"] for t in asyncio.run(gw._totals_now()) if t["name"] == name)


GONE = httpx.ConnectError("no such host")
LOST = httpx.ReadTimeout("no answer")


@pytest.mark.parametrize(
    ("said", "counts"),
    [
        (GONE, "0"),  # it never left
        (httpx.Response(422, json={"error": "no such address"}), "0"),  # refused
        (httpx.Response(404), "0"),
        (httpx.Response(500), "2"),  # may have come after half of it
        (LOST, "2"),
        (httpx.Response(200, json={"state": "done"}), "2"),
        (httpx.Response(200, json={"state": "rejected"}), "0"),  # its answer says so
        (httpx.Response(202, json={}), "2"),
    ],
)
def test_only_what_is_known_not_to_have_happened_is_given_back(tmp_path, monkeypatch, said, counts):
    gw, shop = office(tmp_path, monkeypatch)
    gw.config.tools["send_mail"].answer = (
        type(gw.config.tools["send_mail"])
        .model_fields["answer"]
        .annotation.__args__[0](field="state", done=["done"], failed=["rejected"])
    )
    shop.fails = lambda *_: said
    asyncio.run(ask(gw, "s-1", "send_mail", to=["a@a.test", "b@a.test"]))
    assert used(gw, "mails") == counts


@run
async def test_a_tool_that_refuses_does_not_use_up_the_day(tmp_path, monkeypatch):
    gw, shop = office(tmp_path, monkeypatch)
    shop.fails = lambda *_: httpx.Response(422, json={"error": "bad address"})
    for i in range(50):
        assert await ask(gw, f"s-{i}", "send_mail", to="nobody") == "422"
    shop.fails = lambda *_: None
    assert await ask(gw, "s-x", "send_mail", to=[f"p{i}@a.test" for i in range(10)]) == "ok"


# ------------------------------------------------------------------ the same call again


@run
async def test_a_retry_is_the_same_work(tmp_path, monkeypatch):
    gw, shop = office(tmp_path, monkeypatch)
    ten = [f"p{i}@a.test" for i in range(10)]
    for _ in range(3):
        assert await ask(gw, "s-1", "send_once", to=ten, key="k1") == "ok"
    gw, shop = office(tmp_path, monkeypatch)
    assert await ask(gw, "s-1", "send_once", to=ten, key="k1") == "ok"  # also after a restart
    assert await ask(gw, "s-1", "send_once", to="p@a.test", key="k2") == "total:mails"
    # another session cannot say that it is the same: the key counts within one
    assert await ask(gw, "s-2", "send_once", to=ten, key="k1") == "total:mails"


@run
async def test_a_retry_of_a_call_that_was_given_back_counts_again(tmp_path, monkeypatch):
    """Or the way around the total would be: fail once, then do it with the same key."""
    gw, shop = office(tmp_path, monkeypatch)
    two = ["a@a.test", "b@a.test"]
    shop.fails = lambda *_: httpx.Response(422)
    for i in range(6):  # none of them is made, so there is room for each
        assert await ask(gw, "s", "send_once", to=two, key=f"k{i}") == "422"
    shop.fails = lambda *_: None
    said = [await ask(gw, "s", "send_once", to=two, key=f"k{i}") for i in range(6)]
    assert said == ["ok"] * 5 + ["total:mails"] and shop.count("send_once") == 5


@run
async def test_a_refused_retry_does_not_give_back_what_the_first_try_did(tmp_path, monkeypatch):
    gw, shop = office(tmp_path, monkeypatch)
    ten = [f"p{i}@a.test" for i in range(10)]
    shop.fails = lambda *_: LOST  # sent, and nobody knows what became of it
    assert await ask(gw, "s", "send_once", to=ten, key="k1") == "504"
    shop.fails = lambda *_: httpx.Response(409, json={"error": "already there"})
    assert await ask(gw, "s", "send_once", to=ten, key="k1") == "409"
    assert await ask(gw, "s", "send_once", to="p@a.test", key="k2") == "total:mails"
    # the system of record says that the first one was not made either: now nothing is left of it
    gw._looked.clear()
    assert (await gw.reconcile())["not_committed"] == 1
    shop.fails = lambda *_: None
    assert await ask(gw, "s", "send_once", to="p@a.test", key="k2") == "ok"


@run
async def test_a_lost_call_that_was_made_stays_and_one_that_was_not_is_given_back(tmp_path, monkeypatch):
    gw, shop = office(tmp_path, monkeypatch)
    shop.fails = lambda *_: LOST
    for key in ("made", "not"):
        assert await ask(gw, "s", "send_once", to=[f"p{i}@a.test" for i in range(4)], key=key) == "504"
    shop.done.append(("send_once", {"key": "made"}))
    shop.fails = lambda *_: None
    gw, again = office(tmp_path, monkeypatch)  # and it is still known after a restart
    again.done = shop.done
    assert await gw.reconcile() == {"committed": 1, "not_committed": 1, "undecided": 0}
    assert [t["used"] for t in await gw._totals_now()][0] == "4"
    gw._looked.clear()
    await gw.reconcile()
    assert [t["used"] for t in await gw._totals_now()][0] == "4"


@run
async def test_two_tries_at_once_and_the_first_is_refused(tmp_path, monkeypatch):
    """What the first one gives back is what the second one has done."""
    gw, shop = office(tmp_path, monkeypatch)
    there, second_done, tries = asyncio.Event(), asyncio.Event(), iter([True, False])

    async def slow() -> httpx.Response:
        there.set()
        await soon(second_done.wait())
        return httpx.Response(422)

    shop.fails = lambda *_: slow() if next(tries) else None
    first = asyncio.create_task(ask(gw, "s", "send_once", to=["a@a.test"] * 10, key="k"))
    await soon(there.wait())
    assert await ask(gw, "s", "send_once", to=["a@a.test"] * 10, key="k") == "ok"
    second_done.set()
    assert await first == "422"
    assert (await gw._totals_now())[0]["used"] == "10"


@run
async def test_a_retry_after_the_period_counts_again(tmp_path, monkeypatch):
    gw, shop = office(tmp_path, monkeypatch)
    assert await ask(gw, "s", "send_once", to="p@a.test", key="k") == "ok"
    guard = gw.sessions[("writer", "s")].guard
    guard.counted["send_once:k"]["until"] = time.time() - 1  # what it added has left the total
    for _ in range(2):
        assert await ask(gw, "s", "send_once", to="p@a.test", key="k") == "ok"
    assert (await gw._totals_now())[0]["used"] == "2"
    assert guard.counted["send_once:k"]["until"] > time.time()


class Killed(BaseException):
    """The gateway is gone in the middle of a call."""


@pytest.mark.parametrize("made", [True, False])
@run
async def test_a_crash_in_the_middle_of_a_call_loses_no_count(tmp_path, monkeypatch, made):
    gw, shop = office(tmp_path, monkeypatch)

    def die(tool, args):
        if made:
            shop.done.append((tool, args))
        raise Killed

    shop.fails = die
    with pytest.raises(Killed):
        await ask(gw, "s", "send_once", to=[f"p{i}@a.test" for i in range(8)], key="k")
    gw, again = office(tmp_path, monkeypatch)
    again.done = shop.done
    assert await ask(gw, "s-2", "send_once", to=["a@a.test"] * 3, key="k2") == "total:mails"
    await gw.reconcile()
    assert (await gw._totals_now())[0]["used"] == ("8" if made else "0")


@run
async def test_many_tries_of_unknown_outcome_do_not_grow_and_stay_counted(tmp_path, monkeypatch):
    gw, shop = office(tmp_path, monkeypatch)
    shop.fails = lambda *_: httpx.Response(500)
    for _ in range(40):
        assert await ask(gw, "s", "send_once", to="p@a.test", key="k") == "500"
    [c] = gw.sessions[("writer", "s")].guard.counted.values()
    assert len(c["tries"]) <= 21
    shop.fails = lambda *_: httpx.Response(422)
    await ask(gw, "s", "send_once", to="p@a.test", key="k")
    assert [t["used"] for t in await gw._totals_now()][0] == "1"


# ------------------------------------------------------------------ many at once


@run
async def test_calls_at_the_same_moment_do_not_all_see_the_same_room(tmp_path, monkeypatch):
    gw, shop = office(tmp_path, monkeypatch)
    said = await asyncio.gather(*(ask(gw, f"s-{i}", "send_mail", to="p@a.test") for i in range(60)))
    assert said.count("ok") == 10 == shop.count("send_mail")


@run
async def test_two_gateways_with_one_folder_have_one_total(tmp_path, monkeypatch):
    monkeypatch.setenv("OFFICE_USERS", "a-key-for-both-gateways")
    own = {"shared_dir": str(tmp_path / "shared"), "user_key": "env:OFFICE_USERS"}
    a, one = office(tmp_path / "a", monkeypatch, **own)
    b, two = office(tmp_path / "b", monkeypatch, **own)
    said = await asyncio.gather(
        *(ask(gw, f"s-{gw is a}-{i}", "send_mail", to="p@a.test") for i in range(20) for gw in (a, b))
    )
    assert said.count("ok") == 10 == one.count("send_mail") + two.count("send_mail")
    # what one gave back is known at the other
    one.fails = lambda *_: httpx.Response(422)
    assert await ask(a, "r", "delete_file", name="x") == "422"
    assert (await a._totals_now())[1]["used"] == (await b._totals_now())[1]["used"] == "0"


@run
async def test_a_retry_is_one_at_the_other_gateway_too(tmp_path, monkeypatch):
    monkeypatch.setenv("OFFICE_USERS", "a-key-for-both-gateways")
    own = {"shared_dir": str(tmp_path / "shared"), "user_key": "env:OFFICE_USERS"}
    a, _ = office(tmp_path / "a", monkeypatch, **own)
    b, _ = office(tmp_path / "b", monkeypatch, **own)
    ten = [f"p{i}@a.test" for i in range(10)]
    for gw in (a, b, a):
        assert await ask(gw, "s", "send_once", to=ten, key="k") == "ok"
    for f in (tmp_path / "shared" / "sessions").glob("*.json"):  # swept, or lost
        f.unlink()
    assert await ask(a, "s", "send_once", to=ten, key="k") == "ok"  # this one still knows it
    assert (await b._totals_now())[0]["used"] == "10"


# ------------------------------------------------------------------ a person, and no person


@run
async def test_a_person_can_let_a_call_go_over_it(tmp_path):
    p = load_policy(policy(mails={"action": "REQUIRE_APPROVAL"}))
    e = GuardrailEngine(p)
    args = {"to": ["a@a.test", "b@a.test"], "text": "hi"}
    ctx = ExecutionContext("s", totals={"mails": Decimal(9)})
    d = e.check_tool("send_mail", args, ctx, SessionState())
    assert (d.outcome, d.rule) == ("REQUIRE_APPROVAL", "total:mails")
    assert d.approval_request["params"] == args  # all of it, and nothing of it can be changed afterwards
    ctx.approval = {"id": "ap", "status": "APPROVED", "binding_digest": d.approval_request["binding_digest"]}
    d = e.check_tool("send_mail", args, ctx, SessionState())
    assert d.outcome == "ALLOW" and d.adds == {"mails": 2}  # and it counts
    other = e.check_tool("send_mail", {**args, "text": "ho"}, ctx, SessionState())
    assert other.outcome == "BLOCK"


def test_an_engine_that_was_not_told_the_totals_refuses():
    e = GuardrailEngine(load_policy(POLICY))
    d = e.check_tool("delete_file", {}, ExecutionContext("s"), SessionState())
    assert d.outcome == "BLOCK" and d.wants_totals
    d = e.check_tool("delete_file", {}, ExecutionContext("s", totals={}), SessionState())
    assert d.outcome == "BLOCK" and not d.wants_totals
    assert e.check_tool("whoami", {}, ExecutionContext("s"), SessionState()).outcome == "ALLOW"


@run
async def test_log_only_lets_it_out_and_counts_it(tmp_path, monkeypatch):
    gw, shop = office(tmp_path, monkeypatch, mode="log_only")
    for i in range(12):
        assert await ask(gw, f"s-{i}", "send_mail", to="p@a.test") == "ok"
    assert last_receipt(gw)["decision"] == "BLOCK" and shop.count("send_mail") == 12
    mails = (await gw._totals_now())[0]
    assert (mails["used"], mails["stopped"]) == ("12", 2)
    assert await ask(gw, "s", "send_mail", to=[]) == "ok"  # nobody can count it, and it is no reason to stop
    gw, shop = office(tmp_path, monkeypatch)
    assert await ask(gw, "s", "send_mail", to="p@a.test") == "total:mails"


# ------------------------------------------------------------------ what the platform hears


@run
async def test_the_checkpoint_says_how_much_is_used(tmp_path, monkeypatch):
    gw, _ = office(tmp_path, monkeypatch)
    for i in range(12):
        await ask(gw, f"s-{i}", "send_mail", to="p@a.test")
    assert await gw.checkpoint()
    env = [r for r in gw.spool.pending(100)[0] if r.kind == "checkpoint"][-1].envelope
    said = rc.open_envelope(env, {"office-gw/1": gw.chain.key.public_key()}).payload["totals"]
    assert said[0] == {"name": "mails", "max": "10", "per": "day", "each": None, "used": "10", "stopped": 2}
    assert next(t for t in said if t["name"] == "exports")["used"] is None


@run
async def test_a_policy_without_totals_says_and_does_nothing_new(tmp_path, monkeypatch):
    plain = {k: v for k, v in POLICY.items() if k != "totals"}
    gw, _ = office(tmp_path, monkeypatch, plain)
    monkeypatch.setattr(gw.remembered, "ledger", lambda *_: pytest.fail("nothing to look up"))
    assert await ask(gw, "s", "send_mail", to="p@a.test") == "ok"
    assert await gw.checkpoint()
    env = [r for r in gw.spool.pending(100)[0] if r.kind == "checkpoint"][-1].envelope
    assert "totals" not in rc.open_envelope(env, {"office-gw/1": gw.chain.key.public_key()}).payload


@run
async def test_other_rules_come_first_and_nobody_waits_for_a_total(tmp_path, monkeypatch):
    gw, _ = office(tmp_path, monkeypatch)
    monkeypatch.setattr(gw.remembered, "ledger", lambda *_: pytest.fail("nothing to look up"))
    assert await ask(gw, "s", "send_mail", to="p@a.test", extra=1) == "argument_schema"
    assert await ask(gw, "s", "whoami", person="ann") == "ok"
    assert await ask(gw, "s", "send_once", to="p@a.test") == "idempotency"


@run
async def test_old_totals_are_swept(tmp_path, monkeypatch):
    import os

    gw, _ = office(tmp_path, monkeypatch)
    await ask(gw, "s", "send_mail", to="p@a.test")
    await ask(gw, "s", "delete_file", name="a")
    first, second = (tmp_path / "spool" / "totals").glob("*.json")
    os.utime(first, (time.time() - 15 * 86400,) * 2)
    await gw.store.sweep()
    assert not first.exists() and second.exists() and (tmp_path / "spool" / "totals" / "secret").exists()


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"of": {"send_fax": "calls"}}, "send_fax"),
        ({"of": {}}, "at least 1"),
        ({"of": {"send_mail": {}}}, "one of `sum` and `entries`"),
        ({"of": {"send_mail": {"sum": "a", "entries": "b"}}}, "one of `sum` and `entries`"),
        ({"of": {"send_mail": {"sum": "a.b.c"}}}, "pattern"),
        ({"max": 0}, "greater than 0"),
        ({"max": float("inf")}, "finite"),
        ({"per": "month"}, "hour"),
        ({"action": "ESCALATE"}, "BLOCK"),
    ],
)
def test_a_total_that_would_not_hold_is_refused(change, says):
    with pytest.raises(ValueError, match=says):
        load_policy(policy(mails=change))
