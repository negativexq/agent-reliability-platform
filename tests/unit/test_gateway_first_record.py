"""The record that decides says that the work was not done. Then the gateway reads the record that the tool
itself writes, and no longer takes the tool's word for what it changed (ADR-0067)."""

import asyncio
import time
from typing import Any

import httpx
import pytest
from agentrel_gateway import ToolGateway, load_config
from agentrel_gateway.config import ConfigError
from agentrel_gateway.mcp_server import to_result
from agentrel_gateway.service import ATTESTATION_HEADER, CONTRADICTED, SAY_FIRST, FirstRead, say_record

from tests.unit.parcels import KEY, NEW, OLD, SHIPMENT, Http, ask, looks, over_mcp, parcels, signed, words
from tests.unit.test_gateway import run

BOTH = pytest.mark.parametrize("over", ["http", "mcp"])
FIRST = {
    "tool": "lookup_order",
    "args": {"order_id": "order_id"},
    "found": "id",
    "status": {"field": "address", "done": ["{address}"]},
}
TOO_LATE = {"id": "S-1", "address": OLD, "label_printed": True}
READ = "The system of record was read after this call, with lookup_shipment"
RULED_OUT = f"{READ}: the work was not done, and the record rules it out now."
HALF = "lookup_order shows what the call asked for, and lookup_shipment does not. So it is half done, and a "
HALF += "person has to put that right."
NOT_SHOWN = (
    "The tool's own answer says that the change was made, but lookup_order was read after the call and "
)
NOT_SHOWN += "does not show it."


def setting(answer: Any = True, first: Any = None, settle_s: float = 0, **look: Any) -> dict:
    shows = {"answer": {"field": "order.address", "done": ["{address}"]}} if answer else {}
    decides = looks(settle_s=settle_s, **look)
    return {"change_address": {"reconcile": decides, "first_record": first or FIRST, **shows}}


def says(address: Any = NEW) -> dict:
    return {"order": {"id": "O-1", "address": address}}


def results(gw: ToolGateway) -> list[tuple[str, bool, Any]]:
    """(outcome, half done, what the first record shows) of each reconcile receipt; "-": not in it."""
    found = [p for p in signed(gw) if p.get("kind") == "reconcile"]
    return [
        (p["outcome"], bool(p.get("half_done")), (p.get("first_record") or {"shows": "-"})["shows"])
        for p in found
    ]


def body(a: Any) -> str:
    return a.body.decode()


def later(monkeypatch, seconds: float) -> None:
    """The clock goes on. A test that waits for `settle_s` itself fails on a slow machine, where that is over
    before the call is."""
    now = time.time
    monkeypatch.setattr(time, "time", lambda: now() + seconds)


def started_again(folder, shop) -> ToolGateway:
    config = load_config(folder / "gateway.yaml")
    return ToolGateway(config, upstream_transport=Http(shop), mcp_transport=over_mcp(shop))


def down(over: str) -> Any:
    return httpx.Response(503) if over == "http" else ValueError("down")


# ------------------------------------------------------------------ the tool writes the record that decides


@BOTH
@pytest.mark.parametrize("claims", [True, False])
@run
async def test_one_record_cannot_be_half_done(tmp_path, monkeypatch, over, claims):
    """The tool answers that it was changed, and the only record there is has the old value. That was half
    done by the tool's own word, and a person was called for nothing."""
    gw, shop = parcels(tmp_path, monkeypatch, over, setting(first="same"))
    shop.says, shop.shipment, shop.writes = says() if claims else {}, dict(TOO_LATE), False
    a = await ask(gw)
    same = " The tool's own answer says that the change was made, and this record does not show it."
    assert words(a) == RULED_OUT + (same if claims else "") + " Making it again does not help."
    assert (CONTRADICTED in body(a)) is claims and NEW not in body(a)
    assert results(gw) == [("not_committed", False, "-")]  # signed at once: there is no other to wait for
    assert shop.calls == ["change_address", "lookup_shipment"]


@BOTH
@pytest.mark.parametrize("first", ["same", None])
@run
async def test_nor_when_it_is_known_only_later(tmp_path, monkeypatch, over, first):
    """The label is printed after the agent has its answer. Without the setting there is only the tool's
    word, and by that it is half done."""
    change = setting(first="same")
    change["change_address"]["first_record"] = first
    gw, shop = parcels(tmp_path, monkeypatch, over, change)
    shop.says, shop.shipment, shop.writes = says(), {**TOO_LATE, "label_printed": False}, False
    shop.sees = dict(shop.shipment)
    assert "does not show it yet" in words(await ask(gw)) and results(gw) == []
    shop.sees = dict(TOO_LATE)
    gw._looked.clear()
    await gw.reconcile()
    assert results(gw) == [("not_committed", first is None, "-")]


@run
async def test_it_does_not_wait_for_a_record_that_has_been_read(tmp_path, monkeypatch):
    """`settle_s` is for a record that can be behind. This one has ruled the work out already."""
    gw, shop = parcels(tmp_path, monkeypatch, "http", setting(first="same", settle_s=60))
    shop.says, shop.shipment, shop.writes = says(), dict(TOO_LATE), False
    a = await ask(gw)
    assert a.status == 422 and results(gw) == [("not_committed", False, "-")]
    assert gw.health()["unresolved"] == 0


@run
async def test_and_when_it_is_done_it_is_done(tmp_path, monkeypatch):
    gw, shop = parcels(tmp_path, monkeypatch, "http", setting(first="same"))
    shop.says = says()
    a = await ask(gw)
    assert a.status == 200 and NEW in body(a) and "not" not in words(a)


# ------------------------------------------------------------------ the three results


@BOTH
@pytest.mark.parametrize("tool", ["says changed", "says nothing", "is not asked"])
@pytest.mark.parametrize(
    ("record", "said", "not_said"),
    [
        ("changed", HALF, HALF),
        (
            "not changed",
            NOT_SHOWN,
            "lookup_order was read after the call too, and does not show the change either.",
        ),
        (
            "down",
            "Only the tool's own answer says that the change was made: lookup_order could not be read. As "
            "far as is known it is half done, and a person has to put that right.",
            "lookup_order could not be read, so it is not known whether the call changed anything there.",
        ),
    ],
)
@run
async def test_what_the_first_record_says_counts(tmp_path, monkeypatch, over, tool, record, said, not_said):
    gw, shop = parcels(tmp_path, monkeypatch, over, setting(tool != "is not asked"))
    shop.says = {} if tool == "says nothing" else says()
    shop.shipment, shop.writes = dict(TOO_LATE), record == "changed"
    shop.first_sees = down(over) if record == "down" else None
    a = await ask(gw)
    claimed = tool == "says changed"
    assert words(a) == f"{RULED_OUT} {said if claimed else not_said} Making it again does not help."
    assert a.status == (422 if over == "http" else 200)
    shows = {"changed": True, "not changed": False, "down": None}[record]
    # what the record contradicts is not passed on, and everything else is, as the tool said it
    passed_on = CONTRADICTED not in body(a) and (NEW in body(a) or tool == "says nothing")
    assert passed_on is not (claimed and record == "not changed")
    assert NEW not in body(a) or passed_on
    assert results(gw) == [("not_committed", claimed if shows is None else shows, shows)]

    (p,) = [p for p in signed(gw) if p.get("kind") == "reconcile"]
    assert p["first_record"]["tool"] == "lookup_order" and p["lookup"]["tool"] == "lookup_shipment"
    if record == "down":
        assert p["first_record"]["status"] == (503 if over == "http" else None)
    else:
        assert p["first_record"]["status"] == 200 and p["first_record"]["result_digest"].startswith("sha256:")
    assert shop.calls == ["change_address", "lookup_shipment", "lookup_order"]


@run
async def test_a_record_that_failed_and_a_reason(tmp_path, monkeypatch):
    status = {**SHIPMENT["status"], "failed": ["lost"]}
    gw, shop = parcels(tmp_path, monkeypatch, "http", setting(status=status))
    shop.says, shop.sees, shop.writes = says(), {"id": "S-1", "address": "lost"}, False
    assert words(await ask(gw)) == f"{READ}: it shows that the work was not done. {NOT_SHOWN}"

    why = {"field": "label_printed", "one_of": ["true"], "message": "the label is printed"}
    status = {**SHIPMENT["status"], "failed_if": why}
    gw, shop = parcels(tmp_path / "b", monkeypatch, "http", setting(status=status))
    shop.says, shop.shipment = says(), dict(TOO_LATE)
    heard = words(await ask(gw))
    assert heard == f"{RULED_OUT} {HALF} Making it again does not help. The reason: the label is printed."


@BOTH
@run
async def test_an_account_is_still_active_while_the_tool_says_removed(tmp_path, monkeypatch, over):
    """A fixed value instead of one from the call, and `false` over both protocols."""
    held = {"field": "legal_hold", "one_of": ["true"]}
    person = {"args": {"person": "person"}, "found": "person"}
    badges = {"field": "badges.active", "done": ["false"], "failed_if": held}
    how = {
        "answer": {"field": "removed", "done": ["true"]},
        "reconcile": {"tool": "lookup_badges", **person, "status": badges, "decides": True, "settle_s": 0},
        "first_record": {
            "tool": "lookup_directory",
            **person,
            "status": {"field": "active", "done": ["false"]},
        },
    }
    for writes in (True, False):
        gw, shop = parcels(tmp_path / str(writes), monkeypatch, over, {"remove_person": how})
        shop.stuck, shop.says, shop.writes = {0, 1}, {"removed": True}, writes
        shop.badges["legal_hold"] = True
        heard = words(await ask(gw, "remove_person", person="can"))
        assert ("half done" in heard) is writes and "lookup_directory" in heard
        assert results(gw) == [("not_committed", writes, writes)]


@run
async def test_without_the_setting_nothing_is_read_and_nothing_is_signed_about_it(tmp_path, monkeypatch):
    how = setting()
    del how["change_address"]["first_record"]
    gw, shop = parcels(tmp_path, monkeypatch, "http", how)
    shop.says, shop.shipment, shop.writes = says(), dict(TOO_LATE), False
    assert "so it is half done" in words(await ask(gw)) and "lookup_order" not in shop.calls
    assert results(gw) == [("not_committed", True, "-")]
    assert not any("first_record" in p for p in signed(gw))


@BOTH
@run
async def test_an_agent_on_mcp_gets_only_what_the_record_shows(tmp_path, monkeypatch, over):
    """Through the gateway's own MCP server, as an agent's model sees it. Nothing of the answer is left,
    and nothing in its structured part either."""
    gw, shop = parcels(tmp_path, monkeypatch, over, setting(settle_s=60))
    shop.says, shop.shipment, shop.writes = says(), dict(TOO_LATE), False
    out = await gw.invoke(
        "change_address",
        {"order_id": "O-1", "address": NEW},
        {"authorization": f"Bearer {KEY}", "x-session-id": "s"},
    )
    got = to_result(out)
    texts = [c.text for c in got.content]
    assert got.is_error and NEW not in str(got)
    assert CONTRADICTED in texts[0] and texts[1].startswith(READ) and len(texts) == 2
    # what the tool said can still be proved
    (call,) = [p for p in signed(gw) if p.get("kind") == "call"]
    assert call["upstream"]["result_digest"].startswith("sha256:")


# ------------------------------------------------------------------ what counts as read


@pytest.mark.parametrize(
    ("sees", "shows"),
    [
        (httpx.Response(404), False),  # there is no such record
        ({"id": None}, False),
        ({"id": "O-1", "address": None}, False),  # it has the field, and nothing in it
        ({"id": "O-1", "adress": NEW}, None),  # a wrong name in the configuration is not "not changed"
        ({"address": NEW}, None),  # another answer than the lookup promises
        ({"id": "O-1", "address": [NEW, OLD]}, False),
        ({"id": "O-1", "address": []}, False),
        ({"id": "O-1", "address": [NEW, NEW]}, True),
        (httpx.Response(200, text="<html>"), None),
        (httpx.Response(403, json={"id": "O-1", "address": NEW}), None),
        (httpx.ConnectError("no route"), None),
    ],
)
@run
async def test_only_the_record_itself_says_that_nothing_was_changed(tmp_path, monkeypatch, sees, shows):
    gw, shop = parcels(tmp_path, monkeypatch, "http", setting())
    shop.says, shop.shipment, shop.first_sees = says(), dict(TOO_LATE), sees
    await ask(gw)
    assert results(gw) == [("not_committed", shows is not False, shows)]


# ------------------------------------------------------------------ when it is read


@BOTH
@pytest.mark.parametrize("label", ["not printed", "cannot be read", "not decided"])
@run
async def test_it_is_not_read_when_nothing_says_that_the_work_was_not_done(
    tmp_path, monkeypatch, over, label
):
    gw, shop = parcels(tmp_path, monkeypatch, over, setting(settle_s=60))
    shop.says = says()
    if label != "not printed":
        shop.sees = down(over) if label == "cannot be read" else {**TOO_LATE, "label_printed": False}
    a = await ask(gw)
    await gw.reconcile()
    assert a.status == (202 if over == "http" and label != "not printed" else a.status)
    assert shop.calls.count("lookup_order") == 0 and "lookup_shipment" in shop.calls


@BOTH
@run
async def test_the_agent_does_not_wait_longer_than_the_tool_may_take(tmp_path, monkeypatch, over):
    """2 s for the tool, of which it takes 1.2. The first record would take 5."""
    gw, shop = parcels(tmp_path, monkeypatch, over, setting())

    async def after(seconds: float, answer: Any) -> Any:
        await asyncio.sleep(seconds)
        return answer

    shop.says, shop.shipment = (lambda: after(1.2, says())), dict(TOO_LATE)
    shop.first_sees = lambda: after(5, {"id": "O-1", "address": OLD})
    began = time.monotonic()
    a = await ask(gw)
    assert 1.8 < time.monotonic() - began < 2.4
    assert "lookup_order could not be read" in words(a) and results(gw) == [("not_committed", True, None)]


# ------------------------------------------------------------------ a record that is behind


@BOTH
@pytest.mark.parametrize("late", [True, False])
@run
async def test_a_record_that_does_not_show_it_is_read_once_more(tmp_path, monkeypatch, over, late):
    gw, shop = parcels(tmp_path, monkeypatch, over, setting(settle_s=60))
    shop.says, shop.shipment, shop.writes = says(), dict(TOO_LATE), False
    a = await ask(gw)
    assert words(a) == f"{RULED_OUT} {NOT_SHOWN} Making it again does not help."
    assert a.status == (422 if over == "http" else 200)

    shop.order["address"] = NEW if late else OLD
    seen = list(shop.calls)
    assert (await gw.reconcile())["not_committed"] == 0 and shop.calls == seen  # not before its time
    assert results(gw) == [] and gw.health()["unresolved"] == 1
    later(monkeypatch, 61)
    assert (await gw.reconcile())["not_committed"] == 1
    assert results(gw) == [("not_committed", late, late)]
    await gw.reconcile()
    assert len(results(gw)) == 1 and gw.health()["unresolved"] == 0
    assert shop.calls.count("lookup_order") == 2


@run
async def test_it_waits_over_a_restart(tmp_path, monkeypatch):
    gw, shop = parcels(tmp_path, monkeypatch, "http", setting(settle_s=60))
    shop.says, shop.shipment, shop.writes = says(), dict(TOO_LATE), False
    await ask(gw)
    again = started_again(tmp_path, shop)
    await again.reconcile()
    assert results(again) == [] and again.changes.held == {}
    shop.order["address"] = NEW
    later(monkeypatch, 61)
    await again.reconcile()
    assert results(again) == [("not_committed", True, True)]


@run
async def test_the_last_look_cannot_read_it(tmp_path, monkeypatch):
    """It may have been behind before. What is left is what the tool said."""
    for claimed in (True, False):
        gw, shop = parcels(tmp_path / str(claimed), monkeypatch, "http", setting(settle_s=60))
        shop.says, shop.shipment, shop.writes = says() if claimed else {}, dict(TOO_LATE), False
        await ask(gw)
        shop.first_sees = httpx.Response(503)
        later(monkeypatch, 61)
        await gw.reconcile()
        assert results(gw) == [("not_committed", claimed, None)]


@run
async def test_the_agent_tries_again_meanwhile_and_it_works(tmp_path, monkeypatch):
    """The parcel was lost and is found. The first call is not half done because the second one did it, and
    waiting for its receipt keeps nothing from the second one: it may be made, also under a total of one."""
    status = {**SHIPMENT["status"], "failed": ["lost"]}
    gw, shop = parcels(tmp_path, monkeypatch, "http", setting(settle_s=60, status=status), total=True)
    shop.says, shop.sees, shop.writes = says(), {"id": "S-1", "address": "lost"}, False
    first = await ask(gw)
    assert first.status == 422 and results(gw) == []
    shop.sees, shop.writes = None, True
    second = await ask(gw)
    assert second.status == 200 and "it shows that the work is done" in words(second)
    later(monkeypatch, 61)
    await gw.reconcile()
    assert sorted(results(gw)) == [("committed", False, "-"), ("not_committed", False, False)]
    # and the first one is not given back a second time: the second one has used up the total
    assert (await ask(gw)).status == 403


@run
async def test_a_round_that_began_before_does_not_decide_it_a_second_time(tmp_path, monkeypatch):
    gw, shop = parcels(tmp_path, monkeypatch, "http", setting(settle_s=60))
    shop.says, shop.shipment, shop.writes = says(), dict(TOO_LATE), False
    await ask(gw)
    (entry,) = gw.unresolved.all()
    old = {k: v for k, v in entry.items() if k != "settling"}
    gw._looked[entry["receipt_id"]] = 0.0
    assert gw._due(old) is False and gw._due(entry) is False
    until = entry["settling"]["until"]
    monkeypatch.setattr(time, "time", lambda: until + 1)
    assert gw._due(entry) is True


@run
async def test_what_the_upstream_signed_for_another_receipt_is_not_passed_on(tmp_path, monkeypatch):
    """The shipment signs its answers, each over the id of the receipt that it is for. When it cannot be read
    at the end, the first reading is what there is, without a signature that would not fit."""
    gw, shop = parcels(tmp_path, monkeypatch, "http", setting(settle_s=60))
    by = {ATTESTATION_HEADER: "keyid=shop/1, sig=c2ln"}
    shop.says, shop.writes, shop.sees = says(), False, httpx.Response(200, json=TOO_LATE, headers=by)
    await ask(gw)
    shop.sees = httpx.Response(503)
    later(monkeypatch, 61)
    await gw.reconcile()
    (p,) = [p for p in signed(gw) if p.get("kind") == "reconcile"]
    assert (p["lookup"]["status"], p["lookup"]["attestation"]) == (200, None)


# ------------------------------------------------------------------ the answer was lost


@BOTH
@pytest.mark.parametrize("writes", [True, False])
@run
async def test_a_lost_answer(tmp_path, monkeypatch, over, writes):
    gw, shop = parcels(tmp_path, monkeypatch, over, setting(settle_s=60))
    shop.shipment, shop.writes = dict(TOO_LATE), writes
    shop.says = (lambda: asyncio.sleep(5)) if over == "mcp" else httpx.ReadTimeout("slow")
    assert (await ask(gw)).status in (502, 504)
    assert "lookup_order" not in shop.calls
    later(monkeypatch, 61)
    await gw.reconcile()
    assert results(gw) == [("not_committed", writes, writes)]


@run
async def test_the_gateway_was_killed_before_the_answer(tmp_path, monkeypatch):
    gw, shop = parcels(tmp_path, monkeypatch, "http", setting(settle_s=0))
    shop.shipment = dict(TOO_LATE)

    def killed() -> None:
        raise SystemExit("killed")

    shop.says = killed
    with pytest.raises(SystemExit):
        await ask(gw)
    again = started_again(tmp_path, shop)
    assert again.recovered == 1
    await again.reconcile()
    assert results(again) == [("not_committed", True, True)]


@pytest.mark.parametrize("lost", [False, True])
@run
async def test_the_number_of_the_record_is_in_the_answer(tmp_path, monkeypatch, lost):
    by = {k: v for k, v in FIRST.items() if k != "args"} | {"args_from_answer": {"order_id": "order.id"}}
    gw, shop = parcels(tmp_path, monkeypatch, "http", setting(first=by))
    shop.shipment, shop.says = dict(TOO_LATE), httpx.ReadTimeout("slow") if lost else says()
    await ask(gw)
    await gw.reconcile()
    # without the answer nobody can ask, and nothing was read
    assert results(gw) == [("not_committed", not lost, "-" if lost else True)]
    assert shop.calls.count("lookup_order") == (0 if lost else 1)


# ------------------------------------------------------------------ the sentences and the setting


def test_every_sentence_fits_in_a_header_and_names_both_lookups():
    for shows, said in SAY_FIRST:
        for outcome in ("not_committed", "ruled_out"):
            text = say_record(outcome, "a" * 64, bool(shows), FirstRead("b" * 64, shows), said)
            assert "a" * 64 in text and "b" * 64 in text and "{" not in text
            assert text.isascii() and "\n" not in text
            assert ("half done" in text) is (shows is True or (shows is None and said))
            assert "this call changed" not in text and "call has changed" not in text


NEEDS = "needs `reconcile` with `decides: true`"
SAME = "read twice is not two"


@pytest.mark.parametrize(
    ("over", "change", "why"),
    [
        ("http", {"change_address": {"first_record": FIRST}}, NEEDS),
        ("http", setting(decides=False), NEEDS),
        ("http", {"lookup_order": {"first_record": FIRST}}, NEEDS),
        (
            "http",
            setting(first={**FIRST, "tool": "change_address"}),
            "first_record lookup .* not another tool",
        ),
        ("http", setting(first={**FIRST, "tool": "nobody"}), "first_record lookup .* not another tool"),
        ("http", setting(first={**FIRST, "args": {"number": "order_id"}}), "first_record gives"),
        ("http", setting(first={**FIRST, "args": {}}), "first_record: say with `args`"),
        ("http", setting(first={**FIRST, "found": ""}), "at least 1"),
        ("http", setting(first={k: v for k, v in FIRST.items() if k != "status"}), "status"),
        (
            "http",
            setting(first={**FIRST, "status": {**FIRST["status"], "failed": [OLD]}}),
            "Extra inputs are not permitted",
        ),
        (
            "mcp",
            setting(first={**FIRST, "tool": "remove_person", "args": {"person": "order_id"}}),
            "only reads",
        ),
        ("mcp", setting(first={**FIRST, "args_from_answer": {"n": "header:location"}}), "has no 'header"),
        *((over, setting(first={**FIRST, "tool": "lookup_shipment"}), SAME) for over in ("http", "mcp")),
        # another name for the same address
        ("http", setting() | {"lookup_order": {"path": "/lookup_shipment"}}, SAME),
        ("mcp", setting() | {"lookup_order": {"tool": "lookup_shipment"}}, SAME),
    ],
)
def test_a_setting_that_cannot_work_is_refused(tmp_path, monkeypatch, over, change, why):
    with pytest.raises(ConfigError, match=why):
        parcels(tmp_path, monkeypatch, over, change)


def test_a_secret_argument_is_not_kept_for_it(tmp_path, monkeypatch):
    how = setting(first={**FIRST, "status": {"field": "pin", "done": ["{pin}"]}})
    how["change_address"]["secret_args"] = ["pin"]
    with pytest.raises(ConfigError, match="first_record cannot use secret arguments"):
        parcels(tmp_path, monkeypatch, "http", how)


def test_the_same_tool_may_read_two_records(tmp_path, monkeypatch):
    """One lookup for every record, asked for two of them."""
    parcels(
        tmp_path,
        monkeypatch,
        "http",
        setting(first={**FIRST, "tool": "lookup_shipment", "args": {"order_id": "key"}}),
    )
