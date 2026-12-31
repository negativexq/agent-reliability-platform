"""ADR-0068: the copies of one gateway tell each other which changes are under way and which are done. Two
copies in front of one office, in a shared folder and in PostgreSQL: a bank account, an order, a meeting."""

import asyncio
import contextlib
import json
import multiprocessing
import time
from typing import Any

import httpx
import psycopg
import pytest
from agentrel_gateway.changes import Change, InFolder
from agentrel_gateway.remembered import Remembered, StateUnavailable
from agentrel_guardrails import load_policy

from tests.conftest import DB_OK, TEST_DB
from tests.support.waits import WAIT_S, soon
from tests.unit.parcels import KEY
from tests.unit.test_gateway import run
from tests.unit.test_gateway_office_races import DAY, Desk, Office

URL = TEST_DB.replace("+psycopg", "")
IBAN = {"change_iban": ("employee", "id", "iban", "{iban}")}
postgres = pytest.param(
    "postgres",
    marks=[pytest.mark.integration, pytest.mark.skipif(not DB_OK, reason="PostgreSQL not reachable")],
)


def sql(text: str) -> list[Any]:
    with psycopg.connect(URL, autocommit=True) as c:
        done = c.execute(text)
        return done.fetchall() if done.description else []


class Copies:
    """Two gateways of one agent. Time goes by for both, and in the database too."""

    def __init__(self, tmp_path: Any, monkeypatch: Any, where: str):
        self.where, self.dir, self.patch = where, tmp_path, monkeypatch
        monkeypatch.setenv("OFFICE_USERS", "a-key-for-both-gateways")
        monkeypatch.setenv("OFFICE_DB", URL)
        if where == "postgres":
            sql("DROP TABLE IF EXISTS gone")
            for t in ("sessions", "proofs", "stores", "totals", "changes"):
                sql(f"DROP TABLE IF EXISTS agentrel_gateway_{t}")

    def desk(self, name: str, office: Any, looks: dict[str, Any], again: Any = DAY) -> Desk:
        shared = (
            {"shared_db": "env:OFFICE_DB"}
            if self.where == "postgres"
            else {"shared_dir": str(self.dir / "both")}
        )
        return Desk(self.dir / name, self.patch, office, looks, again, user_key="env:OFFICE_USERS", **shared)

    def pair(self, office: Any, looks: dict[str, Any], again: Any = DAY) -> tuple[Desk, Desk]:
        return self.desk("one", office, looks, again), self.desk("two", office, looks, again)

    async def after(self, desk: Desk, seconds: float) -> list[tuple[str, str]]:
        if self.where == "postgres" and seconds:
            past = f"make_interval(secs => {seconds})"
            sql(f"UPDATE agentrel_gateway_changes SET sent = sent - {past}, ends = ends - {past}")
        return await desk.after(seconds)

    async def told(self) -> None:
        async with asyncio.timeout(3):
            while "wants" not in self.kept():
                await asyncio.sleep(0.01)

    def kept(self) -> str:
        """All that the copies have written down for each other about changes."""
        if self.where == "postgres":
            there = sql("SELECT to_regclass('agentrel_gateway_changes') IS NOT NULL")[0][0]
            return json.dumps(sql("SELECT row_to_json(c) FROM agentrel_gateway_changes c") if there else [])
        files = sorted((self.dir / "both" / "changes").glob("*.json"))
        return json.dumps([[json.loads(f.read_text())] for f in files])


@pytest.fixture(params=["folder", postgres])
def copies(request, tmp_path, monkeypatch) -> Copies:
    return Copies(tmp_path, monkeypatch, request.param)


def bank() -> tuple[Office, dict[str, str]]:
    staff = {"id": "E-7", "iban": "TR-old"}
    return Office(employee=lambda id: staff, change_iban=lambda id, iban: staff.update(iban=iban)), staff


def held(office: Office, iban: str) -> asyncio.Event:
    """The change to this account number is on its way until the event is set."""
    go, use = asyncio.Event(), office.handle_async_request

    async def slow(request: httpx.Request) -> httpx.Response:
        if iban.encode() in await request.aread():
            await soon(go.wait())
        return await use(request)

    office.handle_async_request = slow  # type: ignore[method-assign]
    return go


@pytest.mark.parametrize("arrives", [True, False])
@run
async def test_a_change_without_an_answer_at_the_other_copy(copies, arrives):
    """TR-1 is lost at one copy, TR-2 is made at the other. Nobody hears a firm yes about TR-2, and later the
    one that is there is signed as done, and the other one never."""
    office, staff = bank()
    one, two = copies.pair(office, IBAN)
    office.lost.add("change_iban")
    assert await one.hears("change_iban", id="E-7", iban="TR-1") == "504"
    assert await two.hears("change_iban", id="E-7", iban="TR-2") == "contested"
    if arrives:
        office.arrives()
    assert await two.after(0) == [] == await one.after(0)
    first, second = await copies.after(one, 61), await two.after(0)
    there: list[Any] = [("change_iban", "committed")]
    assert (first, second) == ((there, []) if arrives else ([], there))
    assert staff["iban"] == ("TR-1" if arrives else "TR-2")


@run
async def test_a_change_that_is_being_made_at_the_other_copy(copies):
    """It is known before it leaves, not only once its answer is missing."""
    office, staff = bank()
    one, two = copies.pair(office, IBAN)
    go = held(office, "TR-1")
    first = asyncio.create_task(one.hears("change_iban", "s1", id="E-7", iban="TR-1"))
    await copies.told()
    assert await two.hears("change_iban", "s2", id="E-7", iban="TR-2") == "contested"
    go.set()
    assert await first == "contested"
    await copies.after(one, 61)
    assert (await one.after(0), await two.after(0)) == ([("change_iban", "committed")], [])
    assert staff["iban"] == "TR-1"


@run
async def test_what_is_no_contest(copies):
    """The same value again, another person's account, and a change that is over: each is a firm yes. The
    last one is what a balancer does with two quick calls of one conversation."""
    office, _ = bank()
    people = {i: {"id": i, "iban": "TR-old"} for i in ("E-7", "E-8")}
    office.tools = {
        "employee": lambda id: people[id],
        "change_iban": lambda id, iban: people[id].update(iban=iban),
    }
    one, two = copies.pair(office, IBAN)
    office.lost.add("change_iban")
    assert await one.hears("change_iban", id="E-7", iban="TR-1") == "504"
    assert await two.hears("change_iban", id="E-7", iban="TR-1") == "committed"
    assert await two.hears("change_iban", id="E-8", iban="TR-2") == "committed"
    for n in range(6):
        desk = (one, two)[n % 2]
        assert await desk.hears("change_iban", id="E-8", iban=f"TR-{n}") == "committed"


@run
async def test_changed_again_through_the_other_copy_is_no_alarm(copies):
    """She wants TR-1 today and TR-2 tomorrow. Then an import brings the oldest one back, and that is one."""
    office, staff = bank()
    one, two = copies.pair(office, IBAN)
    assert await one.hears("change_iban", id="E-7", iban="TR-1") == "committed"
    await copies.after(one, DAY / 2)
    assert await two.hears("change_iban", id="E-7", iban="TR-2") == "committed"
    assert await copies.after(one, DAY / 2 + 1) == [("change_iban", "committed")]
    assert one.gw.again.held == {}
    staff["iban"] = "TR-old"
    assert (await copies.after(two, DAY / 2))[-1] == ("change_iban", "no_longer")


@run
async def test_an_earlier_change_at_the_other_copy_does_not_hide_an_alarm(copies):
    office, staff = bank()
    one, two = copies.pair(office, IBAN)
    assert await one.hears("change_iban", id="E-7", iban="TR-1") == "committed"
    await copies.after(one, 5)
    assert await two.hears("change_iban", id="E-7", iban="TR-2") == "committed"
    staff["iban"] = "TR-1"  # what the import brings back is what the first copy had made
    assert (await copies.after(two, DAY + 1))[-1] == ("change_iban", "no_longer")
    assert ("change_iban", "no_longer") not in await one.after(0)


@run
async def test_asked_twice_and_the_first_one_is_known_last(copies):
    """The answer is lost, so she asks again and gets the other copy. What was sent first is found to be done
    a minute after the second one was. When it is gone later, a person hears of it, and once."""
    office, staff = bank()
    one, two = copies.pair(office, IBAN)
    office.lost.add("change_iban")
    assert await one.hears("change_iban", id="E-7", iban="TR-1") == "504"
    assert await two.hears("change_iban", id="E-7", iban="TR-1") == "committed"
    assert await copies.after(one, 61) == [("change_iban", "committed")]
    staff["iban"] = "TR-old"
    assert ("change_iban", "no_longer") not in await copies.after(one, DAY + 1)
    assert (await two.after(0))[-1] == ("change_iban", "no_longer")


@run
async def test_the_second_look_waits_for_an_open_change_of_the_other_copy(copies):
    office, _ = bank()
    one, two = copies.pair(office, IBAN)
    assert await one.hears("change_iban", id="E-7", iban="TR-1") == "committed"
    await copies.after(one, DAY - 5)
    office.lost.add("change_iban")
    assert await two.hears("change_iban", id="E-7", iban="TR-2") == "504"
    office.arrives()
    assert ("change_iban", "no_longer") not in await copies.after(one, 10)
    assert len(one.gw.again.held) == 1  # it is not known yet why it is different
    assert (await copies.after(two, 60))[-1] == ("change_iban", "committed")
    assert ("change_iban", "no_longer") not in await copies.after(one, 120)
    assert one.gw.again.held == {}


@pytest.mark.parametrize("late", [True, False])
@run
async def test_one_copy_cancels_the_order_and_the_other_one_ships_it(copies, late):
    """Two tools, one field. The same place, whatever tool changes it."""
    order = {"id": "O-1", "state": "open"}
    office = Office(
        order=lambda id: order,
        cancel=lambda id: order.update(state="cancelled"),
        ship=lambda id: order.update(state="shipped"),
    )
    looks = {"cancel": ("order", "id", "state", "cancelled"), "ship": ("order", "id", "state", "shipped")}
    one, two = copies.pair(office, looks)
    office.lost.add("cancel")
    assert await one.hears("cancel", id="O-1") == "504"
    assert await two.hears("ship", id="O-1") == "contested"
    if late:
        office.arrives()
    signed = [await copies.after(one, 61), await two.after(0)]
    assert signed == ([[("cancel", "committed")], []] if late else [[], [("ship", "committed")]])


@run
async def test_a_copy_that_was_killed_is_waited_for_and_not_for_ever(copies):
    """Its change left, and nobody is there any more to say what became of it."""
    office, _ = bank()
    one, two = copies.pair(office, IBAN)
    held(office, "TR-1")
    dead = asyncio.create_task(one.hears("change_iban", "s1", id="E-7", iban="TR-1"))
    await copies.told()
    said = copies.kept()
    one.gw.changes.close = one.gw.changes.done = lambda *_: asyncio.sleep(0)  # what a dead one does not do
    dead.cancel()
    await asyncio.gather(dead, return_exceptions=True)
    assert copies.kept() == said
    assert await two.hears("change_iban", "s2", id="E-7", iban="TR-2") == "contested"
    assert (await copies.after(two, 65))[-1] == ("change_iban", "committed")
    assert await two.hears("change_iban", "s2", id="E-7", iban="TR-3") == "committed"


@run
async def test_a_change_that_was_refused_is_not_waited_for(copies):
    office, _ = bank()
    office.tools["change_iban"] = lambda id, iban: httpx.Response(409, json={"error": "closed"})
    one, two = copies.pair(office, IBAN)
    assert await one.hears("change_iban", id="E-7", iban="TR-1") == "409"
    assert json.loads(copies.kept()) == []


@run
async def test_what_is_written_down_names_nobody(copies):
    """Neither the person nor the account number, and nothing stays once a change is done that nobody looks
    at again."""
    office, _ = bank()
    one, two = copies.pair(office, IBAN, None)
    office.lost.add("change_iban")
    assert await one.hears("change_iban", id="E-7", iban="TR-1") == "504"
    text = copies.kept()
    assert "wants" in text and not any(x in text for x in ("E-7", "TR-1", "iban", "employee"))
    assert await two.hears("change_iban", id="E-8", iban="TR-2") == "committed"
    office.arrives()
    await copies.after(one, 61)
    assert json.loads(copies.kept()) == []


@run
async def test_nothing_is_done_for_sure_while_the_others_cannot_be_asked(copies, monkeypatch):
    """The tool has answered and the shared place is away. The agent hears that, and not a firm yes."""
    office, _ = bank()
    one, _ = copies.pair(office, IBAN)

    async def away(*_: Any) -> bool:
        raise StateUnavailable("away")

    with monkeypatch.context() as m:
        m.setattr(one.gw.changes, "contested", away)
        assert await one.hears("change_iban", id="E-7", iban="TR-1") == "unsure"
        assert await one.after(0) == []
    one.gw._looked.clear()
    assert await one.after(1) == [("change_iban", "committed")]


@run
async def test_a_change_that_cannot_be_announced_does_not_leave(copies, monkeypatch):
    office, staff = bank()
    one, _ = copies.pair(office, IBAN)

    async def away(*_: Any) -> None:
        raise StateUnavailable("away")

    with monkeypatch.context() as m:
        m.setattr(one.gw.changes, "open", away)
        assert await one.hears("change_iban", id="E-7", iban="TR-1") == "503"
    assert staff["iban"] == "TR-old" and one.gw.intents.pending() == [] and await one.after(61) == []
    assert await one.hears("change_iban", id="E-7", iban="TR-1") == "committed"


@run
async def test_the_agent_does_not_wait_long_for_a_place_that_hangs(copies, monkeypatch):
    office, _ = bank()
    one, _ = copies.pair(office, IBAN)

    async def hangs(*_: Any) -> bool:
        await asyncio.sleep(60)
        return False

    monkeypatch.setattr(one.gw.changes, "contested", hangs)
    began = time.monotonic()
    assert await one.hears("change_iban", id="E-7", iban="TR-1") == "unsure"
    assert time.monotonic() - began < 5


@pytest.mark.integration
@pytest.mark.skipif(not DB_OK, reason="PostgreSQL not reachable")
@run
async def test_the_database_goes_away_while_the_tool_works(tmp_path, monkeypatch):
    """The real error of a real database, after the change was made and before anybody was told."""
    copies = Copies(tmp_path, monkeypatch, "postgres")
    office, staff = bank()
    one, two = copies.pair(office, IBAN)

    def change(id: str, iban: str) -> None:
        staff.update(iban=iban)
        sql("ALTER TABLE agentrel_gateway_changes RENAME TO gone")

    for desk in (one, two):  # both are connected, and have found their tables
        assert await desk.hears("change_iban", id="E-8", iban="TR-0") == "committed"
    office.tools["change_iban"] = change
    assert await one.hears("change_iban", id="E-7", iban="TR-1") == "unsure"
    # nothing leaves while it is away, not even at the copy that knows of no call
    assert await two.hears("change_iban", id="E-7", iban="TR-2") == "503" and staff["iban"] == "TR-1"
    sql("ALTER TABLE gone RENAME TO agentrel_gateway_changes")
    office.tools["change_iban"] = lambda id, iban: staff.update(iban=iban)
    assert await two.hears("change_iban", id="E-7", iban="TR-2") == "contested"
    # one for E-8 at each copy, and one for what E-7 has now
    assert await copies.after(one, 65) == [("change_iban", "committed")]
    assert await two.after(0) == [("change_iban", "committed")] * 2


@pytest.mark.integration
@pytest.mark.skipif(not DB_OK, reason="PostgreSQL not reachable")
@run
async def test_an_account_that_may_not_make_the_new_table_says_which_one_it_needs(
    tmp_path, monkeypatch, caplog
):
    """After an update: the other tables are there, made by somebody else."""
    copies = Copies(tmp_path, monkeypatch, "postgres")
    office, staff = bank()
    one, two = copies.pair(office, IBAN)
    assert await one.hears("change_iban", id="E-7", iban="TR-1") == "committed"
    sql("DROP TABLE agentrel_gateway_changes")
    monkeypatch.setenv("OFFICE_DB", URL + "?options=-c%20role%3Dpg_write_all_data")
    three = copies.desk("three", office, IBAN)
    assert await three.hears("change_iban", id="E-7", iban="TR-2") == "503" and staff["iban"] == "TR-1"
    assert "agentrel_gateway_changes is missing" in caplog.text and "stores" not in caplog.text


@run
async def test_a_file_that_cannot_be_read_stops_its_record_and_not_for_ever(tmp_path, monkeypatch):
    copies = Copies(tmp_path, monkeypatch, "folder")
    office, _ = bank()
    one, _ = copies.pair(office, IBAN)
    office.lost.add("change_iban")
    await one.hears("change_iban", id="E-7", iban="TR-1")
    (file,) = (tmp_path / "both" / "changes").glob("*.json")
    file.write_text('{"half a fi')
    assert await one.hears("change_iban", id="E-7", iban="TR-2") == "503"
    await one.gw.changes.sweep()
    assert file.exists()
    await one.after(3700)
    await one.gw.changes.sweep()
    assert not file.exists()
    assert await one.hears("change_iban", id="E-7", iban="TR-2") == "committed"


@run
async def test_what_no_longer_counts_is_cleared_away(copies):
    office, _ = bank()
    one, two = copies.pair(office, IBAN)
    office.lost.add("change_iban")
    await one.hears("change_iban", id="E-7", iban="TR-1")  # open for a minute
    await one.hears("change_iban", id="E-8", iban="TR-1")  # done, and known for two days
    for seconds, left in ((0, 2), (65, 1), (3 * DAY, 0)):
        if seconds:
            await copies.after(two, seconds)
        for desk in (one, two):
            await desk.gw.store.sweep()
            await desk.gw.changes.sweep()
        assert len(json.loads(copies.kept())) == left


def _opens(folder: str, start: Any, i: int, locked: bool) -> None:
    async def go() -> None:
        shared = Remembered(folder, load_policy("id: p\ntools: {}\n"), 3600, shared=True)
        if not locked:
            shared.locked = lambda *_: contextlib.nullcontext()  # type: ignore[method-assign]
        changes = InFolder(shared, b"k" * 32)
        assert start.wait(WAIT_S)
        for n in range(60):
            await changes.open(Change(f"{i}-{n}", "one place", str(i), time.time()), time.time() + 60)

    asyncio.run(go())


@pytest.mark.parametrize("locked", [True, False])
def test_four_processes_write_to_one_place_and_none_is_lost(tmp_path, locked):
    ctx = multiprocessing.get_context("spawn")
    start = ctx.Event()
    ps = [ctx.Process(target=_opens, args=(str(tmp_path), start, i, locked)) for i in range(4)]
    for p in ps:
        p.start()
    time.sleep(1.5)  # until each of them waits
    start.set()
    for p in ps:
        p.join(60)
    (file,) = (tmp_path / "changes").glob("*.json")
    kept = len(json.loads(file.read_text()))
    assert kept == 240 if locked else kept < 240  # and without the lock the test would see it


@run
async def test_only_a_tool_with_a_place_costs_anything(copies, monkeypatch):
    """A tool whose work is not looked up asks nobody."""
    office, _ = bank()
    office.tools["send_mail"] = lambda id: {}
    one, _ = copies.pair(office, IBAN)

    async def never(*_: Any) -> None:
        raise AssertionError("asked")

    for name in ("open", "contested", "close", "done", "later"):
        monkeypatch.setattr(one.gw.changes, name, never)
    headers = {"Authorization": f"Bearer {KEY}", "X-Session-Id": "s"}
    assert (await one.gw.call("employee", {"id": "E-7"}, headers)).status == 200
    assert (await one.gw.call("send_mail", {"id": "E-7"}, headers)).status == 200
