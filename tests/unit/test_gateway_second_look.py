"""Does it stay so? (ADR-0064) A call was done; later the gateway reads the record once more. And a call is
not called done while another change of the same record can still arrive."""

import asyncio
import time
from typing import Any

import httpx
import pytest
from agentrel_gateway import ToolGateway
from agentrel_gateway.config import ConfigError

from tests.support.waits import soon
from tests.unit.parcels import (
    NEW,
    OLD,
    SHIPMENT,
    ask,
    done,
    heard,
    looks,
    outcomes,
    parcels,
    signed,
    told,
    words,
)
from tests.unit.test_gateway import run

X, Y, Z = "Papatya Yolu 1, Bursa", "Menekse Sokak 9, Adana", "Cinar Caddesi 3, Rize"
BOTH = pytest.mark.parametrize("over", ["http", "mcp"])


def again(s: float = 3600, **more: Any) -> dict[str, Any]:
    return {"change_address": {"reconcile": looks(look_again_s=s, **more)}}


@pytest.fixture
def clock(monkeypatch):
    """Moves the gateway's clock on."""
    real, ahead = time.time, [0.0]
    monkeypatch.setattr(time, "time", lambda: real() + ahead[0])

    def on(seconds: float) -> None:
        ahead[0] += seconds

    return on


async def to(gw: ToolGateway, address: str, session: str = "s") -> str:
    a = await ask(gw, session=session, order_id="O-1", address=address)
    return heard(a)


async def later(gw: ToolGateway) -> list[str]:
    """One round of what the gateway does by itself."""
    gw._looked.clear()
    await gw.reconcile()
    await gw.look_again()
    return outcomes(gw)


def lost(shop: Any, which: int = 1) -> list[dict[str, Any]]:
    """The answer to one change does not come, and the shop has it in its queue."""
    use, held, n = shop.use, [], [0]

    async def slow(tool: str, args: dict[str, Any]) -> Any:
        if tool == "change_address":
            n[0] += 1
            if n[0] == which:
                held.append(args)
                raise httpx.ReadTimeout("lost")
        return await use(tool, args)

    shop.use = slow
    return held


# ------------------------------------------------------------------ the second look


@BOTH
@pytest.mark.parametrize("stays", [True, False])
@run
async def test_the_record_is_read_once_more(tmp_path, monkeypatch, clock, over, stays):
    gw, shop = parcels(tmp_path, monkeypatch, over, again())
    assert await to(gw, X) == "committed" and gw.health()["second_looks"] == 1
    call = signed(gw)[-2]
    if not stays:
        shop.shipment["address"] = OLD  # a nightly import from the older system
    seen = len(shop.calls)
    assert await later(gw) == ["committed"] and len(shop.calls) == seen  # not yet
    clock(3601)
    assert await later(gw) == (["committed"] if stays else ["committed", "no_longer"])
    assert len(shop.calls) == seen + 1 and gw.health()["second_looks"] == 0
    if not stays:
        last = signed(gw)[-1]
        assert (last["reconciles"], last["context"]) == (call["receipt_id"], call["context"])
        assert last["lookup"]["tool"] == "lookup_shipment"
    clock(100_000)
    await later(gw)
    assert len(shop.calls) == seen + 1  # once


@run
async def test_a_done_the_tool_itself_showed_is_looked_at_too(tmp_path, monkeypatch, clock):
    """Without `decides` nobody had read the record at all."""
    look = {**SHIPMENT, "look_again_s": 60}
    change = {"change_address": {"answer": {"field": "ok", "done": ["true"]}, "reconcile": look}}
    gw, shop = parcels(tmp_path, monkeypatch, "http", change)
    shop.says, shop.shipment["label_printed"] = {"ok": True}, True
    assert (await ask(gw)).status == 200 and shop.calls == ["change_address"]
    clock(61)
    assert await later(gw) == ["no_longer"]


@run
async def test_a_done_that_was_found_out_later_is_looked_at_too(tmp_path, monkeypatch, clock):
    gw, shop = parcels(tmp_path, monkeypatch, "http", again())
    held = lost(shop)
    assert await to(gw, X) == "504"
    shop.shipment["address"] = held[0]["address"]
    assert await later(gw) == ["committed"]
    shop.shipment["address"] = OLD
    clock(3601)
    assert await later(gw) == ["committed", "no_longer"]


@run
async def test_what_the_user_changed_again_is_no_alarm(tmp_path, monkeypatch, clock):
    gw, shop = parcels(tmp_path, monkeypatch, "http", again())
    assert await to(gw, X) == "committed"
    clock(1800)
    assert await to(gw, Y) == "committed" and gw.health()["second_looks"] == 1
    clock(1801)  # when X would have been due
    assert await later(gw) == ["committed"] * 2
    clock(1800)
    assert await later(gw) == ["committed"] * 2 and gw.health()["second_looks"] == 0


@run
async def test_a_later_change_that_failed_does_not_hide_it(tmp_path, monkeypatch, clock):
    """X was done, Y came too late, and then somebody wrote the old address back."""
    gw, shop = parcels(tmp_path, monkeypatch, "http", again())
    assert await to(gw, X) == "committed"
    shop.shipment["label_printed"] = True
    assert await to(gw, Y) == "ruled_out"
    shop.shipment["address"] = OLD
    clock(3601)
    assert await later(gw) == ["committed", "not_committed", "no_longer"]


@run
async def test_a_later_change_that_is_still_open_is_waited_for(tmp_path, monkeypatch, clock):
    gw, shop = parcels(tmp_path, monkeypatch, "http", again(30))
    held = lost(shop, which=2)
    assert await to(gw, X) == "committed"
    clock(20)
    assert await to(gw, Y) == "504"
    shop.shipment["address"] = "being written"
    clock(15)
    assert await later(gw) == ["committed"]  # Y may explain it
    shop.shipment["address"] = held[0]["address"]
    assert await later(gw) == ["committed", "committed"]
    clock(500)
    assert await later(gw) == ["committed", "committed"]


@run
async def test_an_open_change_of_another_record_explains_nothing(tmp_path, monkeypatch, clock):
    gw, shop = parcels(tmp_path, monkeypatch, "http", again(30))
    lost(shop, which=2)
    assert await to(gw, X) == "committed"
    clock(20)
    assert (await ask(gw, order_id="O-2", address=Y)).status == 504
    shop.shipment["address"] = OLD
    clock(15)
    assert await later(gw) == ["committed", "no_longer"]


@run
async def test_changed_while_the_second_look_reads(tmp_path, monkeypatch, clock):
    """The second look at X asks, and Y is done before the answer to that is there."""
    gw, shop = parcels(tmp_path, monkeypatch, "http", again())
    assert await to(gw, X) == "committed"
    clock(3601)
    asked, go = asyncio.Event(), asyncio.Event()

    async def slow() -> Any:
        asked.set()
        await soon(go.wait())
        return dict(shop.shipment)

    shop.sees = slow
    look = asyncio.create_task(gw.look_again())
    await soon(asked.wait())
    shop.sees = None
    assert await to(gw, Y) == "committed"
    go.set()
    assert await look == 0 and outcomes(gw) == ["committed", "committed"]


@run
async def test_undone_with_a_tool_that_wants_no_second_look(tmp_path, monkeypatch, clock):
    """The badges are taken away and later given back on purpose, with another tool."""
    look = {"tool": "lookup_badges", "found": "person", "decides": True}
    off = {**look, "args": {"person": "person"}, "status": {"field": "badges.active", "done": ["false"]}}
    on = {**look, "args": {"person": "order_id"}, "status": {"field": "badges.active", "done": ["true"]}}
    change = {
        "remove_person": {"reconcile": {**off, "look_again_s": 60}},
        "change_address": {"reconcile": on},
    }
    gw, shop = parcels(tmp_path, monkeypatch, "http", change)
    assert words(await ask(gw, "remove_person", person="can")) == told("committed", "lookup_badges")
    shop.before_write = lambda: [b.update(active=True) for b in shop.badges["badges"]]
    assert words(await ask(gw, order_id="can", address="-")) == told("committed", "lookup_badges")
    assert gw.health()["second_looks"] == 0
    clock(61)
    assert await later(gw) == ["committed", "committed"]


@run
async def test_a_record_that_cannot_be_read_is_no_alarm(tmp_path, monkeypatch, clock):
    gw, shop = parcels(tmp_path, monkeypatch, "http", again())
    assert await to(gw, X) == "committed"
    clock(3601)
    for unread in (httpx.Response(503), httpx.ReadTimeout("slow"), httpx.Response(200, json={"parcel": {}})):
        shop.sees = unread
        assert await later(gw) == ["committed"] and gw.health()["second_looks"] == 1
        clock(61)
    shop.sees = httpx.Response(404)  # the record itself is gone
    assert await later(gw) == ["committed", "no_longer"]


@run
async def test_it_survives_a_restart(tmp_path, monkeypatch, clock):
    gw, shop = parcels(tmp_path, monkeypatch, "http", again())
    assert await to(gw, X) == "committed"
    clock(3601)
    gw, shop = parcels(tmp_path, monkeypatch, "http", again())  # the new shop has the old address
    assert gw.health()["second_looks"] == 1
    assert (await later(gw))[-1] == "no_longer"
    gw, _ = parcels(tmp_path, monkeypatch, "http", again())
    assert gw.health()["second_looks"] == 0


@run
async def test_a_restart_without_the_lookup_lets_it_go(tmp_path, monkeypatch, clock):
    gw, _ = parcels(tmp_path, monkeypatch, "http", again())
    assert await to(gw, X) == "committed"
    clock(3601)
    gw, shop = parcels(tmp_path, monkeypatch, "http")
    assert "no_longer" not in await later(gw) and gw.health()["second_looks"] == 0 and shop.calls == []


@run
async def test_it_looks_only_where_it_was_asked_to(tmp_path, monkeypatch, clock):
    gw, shop = parcels(tmp_path, monkeypatch, "http", {"change_address": {"reconcile": looks()}})
    assert await to(gw, X) == "committed" and gw.health()["second_looks"] == 0
    shop.shipment["address"] = OLD
    clock(100_000)
    assert await later(gw) == ["committed"]


# ------------------------------------------------------------------ another change is still on its way


@BOTH
@pytest.mark.parametrize("arrives", ["before", "after", "never"])
@run
async def test_not_done_while_an_earlier_one_can_arrive(tmp_path, monkeypatch, clock, over, arrives):
    """X was given up, Y was made. Never are both signed as done with something else in the parcel."""
    gw, shop = parcels(tmp_path, monkeypatch, over, again())
    if over == "http":
        held = lost(shop)
        assert await to(gw, X) == "504"
    else:
        held, use = [{"address": X}], shop.use

        async def slow(tool: str, args: dict[str, Any]) -> Any:
            if args.get("address") == X:
                await asyncio.sleep(3)
            return await use(tool, args)

        shop.use = slow
        for s in gw.config.mcp_servers.values():
            s.timeout_s = 0.6
        assert await to(gw, X) in ("504", "200")
        shop.use = use
    if arrives == "before":
        shop.shipment["address"] = held[0]["address"]
        assert await later(gw) == ["committed"]
        assert await to(gw, Y) == "committed"
        return
    assert await to(gw, Y) == "contested"
    call = signed(gw)[-1]
    assert call["upstream"]["unknown"] is True and outcomes(gw) == []
    if arrives == "after":
        shop.shipment["address"] = held[0]["address"]
    clock(61)
    assert await later(gw) == ["committed"]
    done = next(p for p in signed(gw) if p["kind"] == "reconcile")
    assert (done["reconciles"] == call["receipt_id"]) is (arrives == "never")


@run
async def test_an_answer_that_shows_the_work_is_not_enough_then(tmp_path, monkeypatch, clock):
    """The tool is believed without a look, and still: another change can replace it."""
    change = {
        "change_address": {"answer": {"field": "address", "done": ["{address}"]}, "reconcile": SHIPMENT}
    }
    gw, shop = parcels(tmp_path, monkeypatch, "http", change)
    lost(shop)
    assert await to(gw, X) == "504"
    shop.says = lambda: {"address": shop.shipment["address"]}
    a = await ask(gw, order_id="O-1", address=Y)
    assert (a.status, words(a)) == (202, told("contested"))
    assert "another change of the same record" in signed(gw)[-1]["reason"]
    clock(61)
    assert await later(gw) == ["committed"]


@run
async def test_the_same_change_again_is_no_contest(tmp_path, monkeypatch):
    gw, shop = parcels(tmp_path, monkeypatch, "http", again())
    lost(shop)
    assert [await to(gw, X), await to(gw, X)] == ["504", "committed"]


@run
async def test_another_record_is_no_contest(tmp_path, monkeypatch):
    gw, shop = parcels(tmp_path, monkeypatch, "http", again())
    lost(shop)
    assert await to(gw, X) == "504"
    a = await ask(gw, order_id="O-2", address=Y)
    assert words(a) == told("committed")


@run
async def test_work_taken_for_later_counts_as_on_its_way(tmp_path, monkeypatch, clock):
    gw, shop = parcels(tmp_path, monkeypatch, "http", again())
    shop.shipment["label_printed"], shop.says = True, httpx.Response(202, json={})
    assert (await ask(gw, order_id="O-1", address=X)).status == 202
    shop.shipment["label_printed"], shop.says = False, {}
    assert await to(gw, Y) == "contested"
    clock(61)
    assert await to(gw, Z) == "committed"


@run
async def test_one_that_is_being_made_counts_too(tmp_path, monkeypatch, clock):
    """Two people at once: Y is written and looked up while X is still under way. X then arrives. Nobody hears
    a firm yes until it is known which of them stays."""
    gw, shop = parcels(tmp_path, monkeypatch, "http", again())
    use, go = shop.use, asyncio.Event()

    async def held(tool: str, args: dict[str, Any]) -> Any:
        if args.get("address") == X:
            await soon(go.wait())
        return await use(tool, args)

    shop.use = held
    x = asyncio.create_task(to(gw, X, "s1"))
    while not gw.changes.held:
        await asyncio.sleep(0.01)
    assert await to(gw, Y, "s2") == "contested"
    go.set()
    assert await x == "contested" and await later(gw) == []
    clock(61)
    assert await later(gw) == ["committed"] and [shop.shipment["address"]] == done(gw) == [X]


@run
async def test_it_is_known_after_a_restart(tmp_path, monkeypatch, clock):
    gw, shop = parcels(tmp_path, monkeypatch, "http", again())
    lost(shop)
    assert await to(gw, X) == "504"
    gw, shop = parcels(tmp_path, monkeypatch, "http", again())
    assert await to(gw, Y) == "contested"
    clock(61)
    assert await later(gw) == ["committed"]


@run
async def test_an_answer_that_shows_nothing_leaves_it_open_too(tmp_path, monkeypatch, clock):
    """Where the record decides, a 200 does not say that the change has arrived."""
    gw, shop = parcels(tmp_path, monkeypatch, "http", again())
    shop.sees = httpx.Response(503)
    assert await to(gw, X) == "202"
    shop.sees = None
    assert await to(gw, Y) == "contested"
    clock(61)
    assert await later(gw) == ["committed"]
    assert await to(gw, Z) == "committed"


@run
async def test_a_no_leaves_nothing_open(tmp_path, monkeypatch):
    """The tool refused it: there is nothing that could still arrive."""
    gw, shop = parcels(tmp_path, monkeypatch, "http", again())
    use = shop.use

    async def refuse(tool: str, args: dict[str, Any]) -> Any:
        return httpx.Response(422, json={}) if args.get("address") == X else await use(tool, args)

    shop.use = refuse
    assert [await to(gw, X), await to(gw, Y)] == ["422", "committed"]


@run
async def test_a_crash_after_done_and_before_the_signature(tmp_path, monkeypatch, clock):
    """The call is of unknown outcome then: it is not looked at as one that was done."""
    change = {"change_address": {"answer": {"field": "ok", "done": ["true"]}}}
    change["change_address"]["reconcile"] = {**SHIPMENT, "look_again_s": 60}
    gw, shop = parcels(tmp_path, monkeypatch, "http", change)
    sign = gw._sign

    async def dies(body: dict[str, Any], *rest: Any) -> Any:
        if gw.again.held:
            raise SystemExit
        return await sign(body, *rest)

    gw._sign, shop.says = dies, {"ok": True}
    shop.shipment["label_printed"] = True
    with pytest.raises(SystemExit):
        await ask(gw)
    gw, shop = parcels(tmp_path, monkeypatch, "http", change)
    assert (gw.health()["second_looks"], gw.health()["unresolved"]) == (0, 1)
    clock(61)
    assert await later(gw) == []
    shop.shipment["address"] = NEW  # it was done after all, and is held from now on
    assert await later(gw) == ["committed"] and gw.health()["second_looks"] == 1


@run
async def test_two_looks_at_one_place_after_a_crash(tmp_path, monkeypatch, clock):
    """The later one was written down, and the earlier one not yet taken away."""
    gw, shop = parcels(tmp_path, monkeypatch, "http", again())
    assert await to(gw, X) == "committed"
    (file,) = gw.again.dir.glob("*.json")
    kept = file.read_text()
    clock(5)
    assert await to(gw, Y) == "committed"
    for name in (file.name, "00000000-0000-4000-8000-000000000000.json", "zzz.json"):
        (gw.again.dir / name).write_text(kept)  # whichever is read first
    (gw.again.dir / "torn.json").write_text('{"due": 1')
    before = dict(shop.shipment)
    gw, shop = parcels(tmp_path, monkeypatch, "http", again())
    shop.shipment = before
    assert gw.health()["second_looks"] == 1
    clock(3601)
    assert await later(gw) == ["committed", "committed"]


@run
async def test_a_record_that_stays_away_is_asked_less_and_less(tmp_path, monkeypatch, clock):
    gw, shop = parcels(tmp_path, monkeypatch, "http", again())
    assert await to(gw, X) == "committed"
    shop.sees = httpx.Response(503)
    clock(3601)
    seen = len(shop.calls)
    for _ in range(24 * 60):  # a day, a minute each
        await gw.look_again()
        clock(60)
    assert 8 <= len(shop.calls) - seen <= 14


# ------------------------------------------------------------------ two tools, one record


@BOTH
@run
async def test_two_tools_that_want_the_opposite(tmp_path, monkeypatch, clock, over):
    """One agent takes the badge away, the answer is lost; another gives it back. And a tool that is looked
    up at another field of the same record has nothing to do with it."""
    look = {"tool": "lookup_badges", "args": {"person": "person"}, "found": "person", "decides": True}
    off = {**look, "status": {"field": "badges.active", "done": ["false"]}}
    on = {**look, "args": {"person": "order_id"}, "status": {"field": "badges.active", "done": ["true"]}}
    other = {**on, "status": {"field": "person", "done": ["can"]}}
    for name, second, says in (("same", on, "contested"), ("other", other, "committed")):
        change = {"remove_person": {"reconcile": off}, "change_address": {"reconcile": second}}
        gw, shop = parcels(tmp_path / name, monkeypatch, over, change)
        use = shop.use

        async def lose(tool: str, args: dict[str, Any], use: Any = use) -> Any:
            if tool == "remove_person":
                await asyncio.sleep(3 if over == "mcp" else 0)
                raise httpx.ReadTimeout("lost")
            return await use(tool, args)

        shop.use = lose
        for s in gw.config.mcp_servers.values():
            s.timeout_s = 0.6
        await ask(gw, "remove_person", person="can")
        a = await ask(gw, order_id="can", address="-")
        assert words(a) == told(says, "lookup_badges")


@run
async def test_a_refund_that_is_taken_back(tmp_path, monkeypatch, clock):
    """Looked up by the call's own key: the bank paid, and booked it back a day later. Another refund of the
    same order, with a key of its own, is another matter."""
    status = {"field": "state", "done": ["paid"], "failed": ["refused"]}
    look = {"tool": "lookup_shipment", "args": {"order_id": "key"}, "found": "id", "status": status}
    gw, shop = parcels(
        tmp_path,
        monkeypatch,
        "http",
        {"change_address": {"reconcile": {**look, "decides": True, "look_again_s": 86_400}}},
    )
    bank: dict[str, str] = {}

    async def use(tool: str, args: dict[str, Any]) -> Any:
        if tool == "change_address":
            bank[args["key"]] = "paid"
            return {}
        return {"id": args["order_id"], "state": bank.get(args["order_id"])}

    shop.use = use
    for key in ("k-1", "k-2"):
        a = await ask(gw, order_id="O-1", address="100 TRY", key=key)
        assert words(a) == told("committed")
    assert gw.health()["second_looks"] == 2
    bank["k-1"] = "booked back"
    clock(86_401)
    assert await later(gw) == ["committed", "committed", "no_longer"]


# ------------------------------------------------------------------ the configuration


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (
            {"change_address": {"reconcile": {**SHIPMENT, "status": None, "look_again_s": 60}}},
            "needs `status`",
        ),
        ({"lookup_order": {"reconcile": {**SHIPMENT, "look_again_s": 60}}}, "not for a GET route"),
        (again(0), "greater than 0"),
    ],
)
def test_a_setting_that_cannot_work_is_refused(tmp_path, monkeypatch, change, why):
    with pytest.raises(ConfigError, match=why):
        parcels(tmp_path, monkeypatch, "http", change)
