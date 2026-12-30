"""The same two rules (ADR-0064) with the work of an office: a bank account, a mailing list, sessions, an
order, a meeting. Each has its records and something that happens beside the agent. Where the gateway still
says "done" and the person does not have it, the test says so: those are its limits."""

import json
import time
from collections.abc import Callable
from typing import Any

import httpx
import pytest
import yaml
from agentrel_gateway import ToolGateway, load_config
from agentrel_gateway.service import write_signing_key
from agentrel_guardrails import receipts as rc

from tests.unit.parcels import KEY, heard
from tests.unit.test_gateway import run

DAY = 86_400


class Office(httpx.AsyncBaseTransport):
    """Its tools are functions. A call in `lost` is kept and not answered: the office may still get to it."""

    def __init__(self, **tools: Callable[..., Any]) -> None:
        self.tools, self.lost, self.late = tools, set(), []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body, tool = await request.aread(), request.url.path.strip("/")
        args = json.loads(body) if body else dict(request.url.params)
        if tool in self.lost:
            self.lost.discard(tool)
            self.late.append((tool, args))
            raise httpx.ReadTimeout("lost")
        said = self.tools[tool](**args)
        return said if isinstance(said, httpx.Response) else httpx.Response(200, json=said or {})

    def arrives(self) -> None:
        for tool, args in self.late:
            self.tools[tool](**args)


class Desk:
    """A gateway in front of the office. `looks`: tool -> where it is looked up, by what, and what has to be
    there."""

    def __init__(
        self, folder: Any, monkeypatch: Any, office: Any, looks: dict[str, Any], again=DAY, **config: Any
    ):
        self.now, self.looks = 0.0, looks
        real = time.time
        monkeypatch.setattr(time, "time", lambda: real() + self.now)
        monkeypatch.setenv("OFFICE_AGENT", KEY)
        folder.mkdir(exist_ok=True)
        write_signing_key(folder / "key")
        tools: dict[str, Any] = {}
        rules: dict[str, Any] = {}
        for name in office.tools:
            route: dict[str, Any] = {"upstream": "office", "path": f"/{name}"}
            if name in looks:
                record, by, field, done = looks[name]
                status = {"field": field, "done": [done] if isinstance(done, str) else done}
                look = {"tool": record, "args": {by: by}, "found": by, "status": status, "decides": True}
                look |= {"look_again_s": again} if again else {}
                route |= {"method": "POST", "body": "arguments", "reconcile": look}
            else:
                route |= {"query": {by: by for _, by, *_ in looks.values()}}
            tools[name] = route
            label = "changes_state" if name in looks else "reads_private"
            rules[name] = {"authentication": "none", "labels": [label]}
        (folder / "policy.yaml").write_text(yaml.safe_dump({"id": "office", "tools": rules}))
        config = {
            "gateway_id": "office-gw",
            "agent": "office",
            "agents": [{"token": "env:OFFICE_AGENT", "credential_id": "a"}],
            "policy": "policy.yaml",
            "signing": {"key_id": "office-gw/1", "key_file": "key"},
            "spool_dir": "spool",
            "upstreams": {"office": {"url": "http://office", "timeout_s": 2}},
            "tools": tools,
            **config,
        }
        (folder / "gateway.yaml").write_text(yaml.safe_dump(config))
        self.gw = ToolGateway(load_config(folder / "gateway.yaml"), upstream_transport=office)

    async def hears(self, tool: str, session: str = "s", **args: Any) -> str:
        a = await self.gw.call(tool, args, {"Authorization": f"Bearer {KEY}", "X-Session-Id": session})
        return heard(a, self.looks[tool][0] if tool in self.looks else "")

    async def after(self, seconds: float) -> list[tuple[str, str]]:
        """What is signed about the calls once so much time has gone by: (tool, outcome)."""
        self.now += seconds
        self.gw._looked.clear()
        await self.gw.reconcile()
        await self.gw.look_again()
        public = {"office-gw/1": self.gw.chain.key.public_key()}
        found = [r for r in self.gw.spool.pending(10_000)[0] if r.kind == "receipt"]
        said = [rc.open_envelope(r.envelope, public).payload for r in found]
        return [(p["tool"], p["outcome"]) for p in said if p.get("kind") == "reconcile"]


@run
async def test_the_import_brings_the_old_bank_account_back(tmp_path, monkeypatch):
    """The salary would go to the closed account. Noticed the day after, and not on payday."""
    staff = {"id": "E-7", "iban": "TR-old"}
    office = Office(employee=lambda id: staff, change_iban=lambda id, iban: staff.update(iban=iban))
    desk = Desk(tmp_path, monkeypatch, office, {"change_iban": ("employee", "id", "iban", "{iban}")})
    assert await desk.hears("change_iban", id="E-7", iban="TR-new") == "committed"
    staff["iban"] = "TR-old"  # at night, from the system it was not changed in
    assert await desk.after(DAY + 1) == [("change_iban", "committed"), ("change_iban", "no_longer")]


@run
async def test_a_colleague_corrects_it_on_purpose(tmp_path, monkeypatch):
    """The record does not say why it is different, so a person is asked here too. A needless one."""
    staff = {"id": "E-7", "iban": "TR-old"}
    office = Office(employee=lambda id: staff, change_iban=lambda id, iban: staff.update(iban=iban))
    desk = Desk(tmp_path, monkeypatch, office, {"change_iban": ("employee", "id", "iban", "{iban}")})
    assert await desk.hears("change_iban", id="E-7", iban="TR-new") == "committed"
    staff["iban"] = "TR-typo-corrected"
    assert (await desk.after(DAY + 1))[-1] == ("change_iban", "no_longer")


@pytest.mark.parametrize("record", ["profile", "campaign"])
@run
async def test_the_list_of_the_campaign_was_taken_before(tmp_path, monkeypatch, record):
    """She unsubscribes at ten, the list for eleven was taken at nine. The profile says "unsubscribed" for
    ever, and no second look at it helps: the gateway has to be shown the list the mails go out by."""
    profile = {"mail": "ada@x", "wants": True}
    campaign = {"mail": "ada@x", "wants": True}  # a copy of nine o'clock
    office = Office(
        profile=lambda mail: profile,
        campaign=lambda mail: campaign,
        unsubscribe=lambda mail: profile.update(wants=False),
    )
    desk = Desk(tmp_path, monkeypatch, office, {"unsubscribe": (record, "mail", "wants", "false")})
    heard, signed = await desk.hears("unsubscribe", mail="ada@x"), await desk.after(DAY + 1)
    assert campaign["wants"]  # the mail goes out in both
    if record == "profile":
        assert (heard, signed) == ("committed", [("unsubscribe", "committed")])  # a limit
    else:
        assert (heard, signed) == ("undecided", [])


@run
async def test_somebody_who_left_comes_in_again(tmp_path, monkeypatch):
    """Every session is closed, and the password of an app on the phone was not: an hour later it opens a new
    one. The list of sessions shows that. A token that is good by itself until it ends is in no such list."""
    sessions = {"person": "can", "sessions": [{"open": True}, {"open": True}]}

    def close(person: str) -> None:
        sessions["sessions"] = [{"open": False}, {"open": False}]

    office = Office(sessions=lambda person: sessions, close_sessions=close)
    looks = {"close_sessions": ("sessions", "person", "sessions.open", "false")}
    desk = Desk(tmp_path, monkeypatch, office, looks, again=2 * 3600)
    assert await desk.hears("close_sessions", person="can") == "committed"
    sessions["sessions"].append({"open": True})
    assert (await desk.after(2 * 3600 + 1))[-1] == ("close_sessions", "no_longer")


def orders(guarded: bool) -> tuple[Office, dict[str, str]]:
    """A shop. `guarded`: what is shipped cannot be cancelled and the other way round, as it should be."""
    state = {"O-1": "open"}

    def to(new: str) -> Callable[..., Any]:
        def change(order: str) -> Any:
            if guarded and state[order] != "open":
                return httpx.Response(409, json={"error": f"it is {state[order]}"})
            state[order] = new
            return None

        return change

    status = {"status": lambda order: {"order": order, "state": state[order]}}
    return Office(**status, cancel=to("cancelled"), ship=to("shipped")), state


SHIPPING = {
    "cancel": ("status", "order", "state", "cancelled"),
    "ship": ("status", "order", "state", ["shipped", "delivered"]),
}


@pytest.mark.parametrize("guarded", [True, False])
@pytest.mark.parametrize("arrives", ["before", "after", "never"])
@run
async def test_one_agent_cancels_and_another_one_ships(tmp_path, monkeypatch, arrives, guarded):
    """Two tools, one order, and the answer to the cancellation is lost. Whatever the shop allows and whenever
    it arrives: nobody is promised the parcel, and what is signed in the end is what the order says."""
    office, state = orders(guarded)
    office.lost.add("cancel")
    desk = Desk(tmp_path, monkeypatch, office, SHIPPING)
    assert await desk.hears("cancel", "first", order="O-1") == "504"
    if arrives == "before":
        office.arrives()
    heard = await desk.hears("ship", "second", order="O-1")
    assert heard == ("409" if arrives == "before" and guarded else "contested")
    if arrives == "after":
        office.arrives()
    signed = await desk.after(61)
    assert signed == [("cancel" if state["O-1"] == "cancelled" else "ship", "committed")]


@pytest.mark.parametrize("later", ["delivered", "lost on the way"])
@run
async def test_work_goes_on_after_it_was_done(tmp_path, monkeypatch, later):
    """A parcel that was sent is delivered the day after: that is no alarm, because `done` names the states
    that follow as well. With `done: [shipped]` alone it would be one."""
    office, state = orders(True)
    for done, alarm in ((["shipped", "delivered"], later != "delivered"), (["shipped"], True)):
        state["O-1"] = "open"
        looks = {"ship": ("status", "order", "state", done), "cancel": SHIPPING["cancel"]}
        desk = Desk(tmp_path / str(len(done)), monkeypatch, office, looks)
        assert await desk.hears("ship", order="O-1") == "committed"
        state["O-1"] = later
        assert (("ship", "no_longer") in await desk.after(DAY + 1)) is alarm


@pytest.mark.parametrize("record", ["meeting", "room"])
@run
async def test_the_meeting_moved_and_the_room_did_not(tmp_path, monkeypatch, record):
    """The rooms are booked in a system of their own, and one lookup shows one record. The calendar is right
    at once and for ever; the room is still booked for two o'clock. Which of them people go by is for the one
    who sets it up to say."""
    meeting, room = {"id": "M-1", "at": "14:00"}, {"id": "M-1", "at": "14:00"}
    office = Office(
        meeting=lambda id: meeting, room=lambda id: room, move=lambda id, at: meeting.update(at=at)
    )
    desk = Desk(tmp_path, monkeypatch, office, {"move": (record, "id", "at", "{at}")})
    heard, signed = await desk.hears("move", id="M-1", at="16:00"), await desk.after(DAY + 1)
    if record == "meeting":
        assert (heard, signed) == ("committed", [("move", "committed")])  # a limit
    else:
        assert (heard, signed) == ("undecided", [])


@run
async def test_two_gateways_do_not_know_of_each_other(tmp_path, monkeypatch):
    """They share nothing. Copies that do are in `test_gateway_copies_open_changes.py`. The second look of the
    one that was replaced still finds it."""
    staff = {"id": "E-7", "iban": "TR-old"}
    office = Office(employee=lambda id: staff, change_iban=lambda id, iban: staff.update(iban=iban))
    looks = {"change_iban": ("employee", "id", "iban", "{iban}")}
    one = Desk(tmp_path / "one", monkeypatch, office, looks)
    two = Desk(tmp_path / "two", monkeypatch, office, looks)
    office.lost.add("change_iban")
    assert await one.hears("change_iban", id="E-7", iban="TR-1") == "504"
    assert await two.hears("change_iban", id="E-7", iban="TR-2") == "committed"  # a limit: not "contested"
    office.arrives()
    assert await one.after(61) == [("change_iban", "committed")]
    assert await two.after(DAY + 1) == [("change_iban", "committed"), ("change_iban", "no_longer")]


@run
async def test_changed_again_through_another_gateway(tmp_path, monkeypatch):
    """She wants TR-1 today and TR-2 tomorrow, in another conversation that another gateway serves, and they
    share nothing. A needless question to a person: the first one does not know why it is different."""
    staff = {"id": "E-7", "iban": "TR-old"}
    office = Office(employee=lambda id: staff, change_iban=lambda id, iban: staff.update(iban=iban))
    looks = {"change_iban": ("employee", "id", "iban", "{iban}")}
    one = Desk(tmp_path / "one", monkeypatch, office, looks)
    two = Desk(tmp_path / "two", monkeypatch, office, looks)
    assert await one.hears("change_iban", id="E-7", iban="TR-1") == "committed"
    assert await two.hears("change_iban", id="E-7", iban="TR-2") == "committed"
    assert (await one.after(DAY + 1))[-1] == ("change_iban", "no_longer")  # a limit


@pytest.mark.parametrize("arrives", ["before", "after"])
@run
async def test_the_backend_that_refuses_what_is_older(tmp_path, monkeypatch, arrives):
    """What the guide recommends: each change names the version it saw, and the backend answers 412 to one
    that saw an older one. Then the order in which they arrive decides, and nobody overwrites what they have
    not seen."""
    staff = {"id": "E-7", "iban": "TR-old", "version": 1}

    def change(id: str, iban: str, version: int) -> Any:
        if version != staff["version"]:
            return httpx.Response(412, json={"error": "it was changed since"})
        staff.update(iban=iban, version=version + 1)
        return None

    office = Office(employee=lambda id: staff, change_iban=change)
    office.lost.add("change_iban")
    desk = Desk(tmp_path, monkeypatch, office, {"change_iban": ("employee", "id", "iban", "{iban}")})
    assert await desk.hears("change_iban", id="E-7", iban="TR-1", version=1) == "504"
    if arrives == "before":
        office.arrives()
        assert await desk.hears("change_iban", id="E-7", iban="TR-2", version=1) == "412"
        assert await desk.after(61) == [("change_iban", "committed")] and staff["iban"] == "TR-1"
        assert await desk.hears("change_iban", id="E-7", iban="TR-2", version=2) == "committed"  # read again
    else:
        assert await desk.hears("change_iban", id="E-7", iban="TR-2", version=1) == "contested"
        office.arrives()
        assert await desk.after(61) == [("change_iban", "committed")]
    assert staff["iban"] == "TR-2" and "no_longer" not in str(await desk.after(DAY + 1))
