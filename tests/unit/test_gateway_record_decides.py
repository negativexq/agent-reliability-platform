"""The record that the next step reads says whether work is done (ADR-0063). An order took its new
address, and the parcel went to the old one: the label was printed already. The tool's answer and the order
both looked right, so the gateway signed "done"."""

import asyncio
import json

import httpx
import pytest
from agentrel_gateway import service
from agentrel_gateway.config import ConfigError
from agentrel_gateway.service import SAY_ACCEPTED, SAY_NOT_SHOWN, SAY_RECORD

from tests.unit.parcels import NEW, OLD, PRINTED, SHIPMENT, ask, looks, outcomes, parcels, signed, told, words
from tests.unit.test_gateway import run

BOTH = pytest.mark.parametrize("over", ["http", "mcp"])
ORDER = {**SHIPMENT, "tool": "lookup_order"}
UPDATED = {"order": {"id": "O-1", "address": NEW}}


def how(answer: str | None, look: dict) -> dict:
    shows = {"answer": {"field": answer, "done": ["{address}"]}} if answer else {}
    return {"change_address": {**shows, "reconcile": look}}


OPEN = {
    "constraints": [
        {
            "arg": "order_id",
            "op": "in",
            "fact": "shipments.{order_id}.open_for",
            "message": "the label is printed, so the parcel goes to the old address",
        }
    ]
}
FRESH = {
    "facts": {"shipments.{order_id}.open_for": {"tool": "lookup_shipment", "refresh": "before_change"}},
    "observer": "tests.unit.parcels:observe",
}

# what was measured before: only the setting that names a field the answer does not have was right
SETTINGS = {
    "the order": how("order.address", ORDER),
    "the parcel, after the answer": how("order.address", SHIPMENT),
    "the parcel, by a detour": how("shipment.address", SHIPMENT),
    "the parcel decides": how(None, looks()),
    "the parcel decides, whatever the answer has": how("order.address", looks()),
}
SHIPPED_WRONG = {("the order", "{}"), ("the order", "order"), ("the parcel, after the answer", "order")}


@BOTH
@pytest.mark.parametrize("says", ["{}", "order"])
@pytest.mark.parametrize("printed", [False, True])
@pytest.mark.parametrize("name", SETTINGS)
@run
async def test_which_record_says_done(tmp_path, monkeypatch, over, name, printed, says):
    gw, shop = parcels(tmp_path, monkeypatch, over, SETTINGS[name])
    shop.shipment["label_printed"], shop.says = printed, {} if says == "{}" else UPDATED
    a = await ask(gw)
    assert (shop.order["address"], shop.shipment["address"]) == (NEW, OLD if printed else NEW)
    looked = "lookup_order" if name.startswith("the order") else "lookup_shipment"
    done = a.status == 200 and words(a) in ("", told("committed", looked))
    assert done is (not printed or (name, says) in SHIPPED_WRONG)
    if "decides" not in name:
        return
    call, found = signed(gw)[-2:]
    assert call["upstream"]["status"] == 200 and call["upstream"]["unknown"] is True
    assert "only the system of record says" in call["reason"]
    assert (found["reconciles"], found["lookup"]["tool"]) == (call["receipt_id"], "lookup_shipment")
    assert found["outcome"] == ("not_committed" if printed else "committed")
    half = printed and says == "order" and name.endswith("whatever the answer has")  # ADR-0066
    assert words(a) == told("ruled_out" if printed else "committed", half_done=half)
    assert found.get("half_done", False) is half
    assert a.status == (422 if printed and over == "http" else 200)
    assert over == "http" or json.loads(a.body).get("isError", False) is printed
    assert shop.calls == ["change_address", "lookup_shipment"]


@BOTH
@run
async def test_a_label_with_the_new_address_on_it_is_done(tmp_path, monkeypatch, over):
    gw, shop = parcels(tmp_path, monkeypatch, over, how(None, looks()))

    def printed_with_it():
        shop.shipment["label_printed"] = True
        return {}

    shop.says = printed_with_it
    a = await ask(gw)
    assert (a.status, words(a)) == (200, told("committed")) and outcomes(gw) == ["committed"]


# ------------------------------------------------------------------ a record that cannot be read


async def slow():
    await asyncio.sleep(5)


@pytest.mark.parametrize(
    ("over", "sees", "note"),
    [
        ("http", httpx.Response(503, json={"id": "S-1", "address": NEW}), SAY_NOT_SHOWN),
        ("http", httpx.Response(401), SAY_NOT_SHOWN),
        ("http", httpx.ConnectError("down"), SAY_NOT_SHOWN),
        ("http", slow, SAY_NOT_SHOWN),
        ("http", httpx.Response(200, json={"parcel": {"address": NEW}}), SAY_NOT_SHOWN),
        ("http", httpx.Response(200, content=b"<html>please sign in"), SAY_NOT_SHOWN),
        ("http", httpx.Response(200, json=[{"id": "S-1", "address": NEW}]), SAY_NOT_SHOWN),
        ("http", httpx.Response(404), told("undecided")),
        ("http", {"id": "S-1", "street": NEW}, told("undecided")),
        ("mcp", ValueError("down"), SAY_NOT_SHOWN),
        ("mcp", slow, SAY_NOT_SHOWN),
        ("mcp", {"parcel": {"address": NEW}}, SAY_NOT_SHOWN),
        ("mcp", {"id": None}, told("undecided")),
        ("mcp", {"id": "S-1", "street": NEW}, told("undecided")),
    ],
)
@run
async def test_what_cannot_be_read_is_not_done(tmp_path, monkeypatch, over, sees, note):
    """Whatever the tool said, and it says here that it did it."""
    gw, shop = parcels(tmp_path, monkeypatch, over, how("order.address", looks()))
    for u in (*gw.config.upstreams.values(), *gw.config.mcp_servers.values()):
        u.timeout_s = 0.6
    shop.says, shop.sees = UPDATED, sees
    a = await ask(gw)
    assert (a.status, words(a), outcomes(gw)) == (202, note, []) and gw.health()["unresolved"] == 1
    assert json.dumps(NEW) in a.body.decode()  # the tool's own words stay
    shop.sees = None  # and it is found out later
    gw._looked.clear()
    assert (await gw.reconcile())["committed"] == 1 and outcomes(gw) == ["committed"]


# ------------------------------------------------------------------ as before


@run
async def test_work_accepted_for_later_and_a_lost_answer_are_as_before(tmp_path, monkeypatch):
    gw, shop = parcels(tmp_path, monkeypatch, "http", how(None, looks()))
    shop.says = httpx.Response(202, json={})
    a = await ask(gw)
    assert (a.status, words(a)) == (202, SAY_ACCEPTED) and shop.calls == ["change_address"]
    assert "has not said that it is done" in signed(gw)[-1]["reason"]
    shop.says = httpx.ReadTimeout("lost")
    assert (await ask(gw)).status == 504 and shop.calls == ["change_address"] * 2
    assert (await gw.reconcile())["committed"] == 2


@run
async def test_a_tool_that_says_no_is_believed(tmp_path, monkeypatch):
    change = how(None, looks())
    change["change_address"]["answer"] = {"field": "ok", "done": ["true"], "failed": ["false"]}
    gw, shop = parcels(tmp_path, monkeypatch, "http", change)
    shop.says = {"ok": False}
    assert (await ask(gw)).status == 422 and shop.calls == ["change_address"]
    shop.says, shop.shipment["label_printed"], shop.shipment["address"] = {"ok": True}, True, OLD
    assert words(await ask(gw)) == told("ruled_out", half_done=True)


@run
async def test_an_error_of_the_tool_stays_an_error(tmp_path, monkeypatch):
    gw, shop = parcels(tmp_path, monkeypatch, "http", how(None, looks()))
    shop.says = httpx.Response(500, json={})
    assert (await ask(gw)).status == 500 and shop.calls == ["change_address"]


@run
async def test_an_answer_too_large_to_read_is_not_taken_for_done(tmp_path, monkeypatch):
    gw, shop = parcels(tmp_path, monkeypatch, "http", how(None, looks()), max_response_bytes=2000)
    shop.shipment["label_printed"], shop.says = True, {"text": "x" * 3000}
    a = await ask(gw)
    assert a.status >= 400 and outcomes(gw) == ["not_committed"]


# ------------------------------------------------------------------ not done, and not possible any more


@run
async def test_what_may_have_changed_something_still_counts(tmp_path, monkeypatch):
    """One change a day. The order was written, so a second is refused. A plain "failed" gives it back."""
    for i, (look, second) in enumerate(
        [
            (looks(), 403),
            (looks(status={**SHIPMENT["status"], "failed": [OLD]}), 422),
        ]
    ):
        gw, shop = parcels(tmp_path / str(i), monkeypatch, "http", how(None, look), total=True)
        shop.shipment["label_printed"] = True
        assert [(await ask(gw)).status, (await ask(gw)).status] == [422, second]


@pytest.mark.parametrize("with_new", [False, True])
@run
async def test_a_retry_hears_what_became_of_the_first(tmp_path, monkeypatch, with_new):
    """The same call again, after the label was printed. One that did it is decided as the first time was
    (ADR-0049). One that did not is refused, and does not hear that nothing had been done."""
    rule = {"change_address": {**OPEN, "idempotency": {"key_arg": "key"}}}
    gw, shop = parcels(tmp_path, monkeypatch, "http", how(None, looks()), rule, **FRESH)
    given = {"order_id": "O-1", "address": NEW, "key": "k-1"}
    if not with_new:
        shop.before_write = lambda: shop.shipment.update(label_printed=True)
    first = await ask(gw, **given)
    assert first.status == (200 if with_new else 422)
    assert next(iter(gw.sessions.values())).carried_out == {"change_address:k-1": with_new}
    shop.shipment["label_printed"] = True
    again = await ask(gw, **given)
    if with_new:
        assert (again.status, words(again)) == (200, told("committed"))
    else:
        assert again.status == 403 and shop.changes == 1
        assert "may have been carried out" in json.loads(again.body)["error"]["reason"]


@BOTH
@run
async def test_the_label_is_printed_later(tmp_path, monkeypatch, over):
    """The shipping system is slow: nothing is decided at first, then the old address goes out."""
    gw, shop = parcels(tmp_path, monkeypatch, over, how(None, looks()))
    shop.sees = {"id": "S-1", "address": OLD, "label_printed": False}
    a = await ask(gw)
    assert (a.status, words(a), outcomes(gw)) == (202, told("undecided"), [])
    shop.sees = {"id": "S-1", "address": OLD, "label_printed": True}
    gw._looked.clear()
    assert await gw.reconcile() == {"committed": 0, "not_committed": 1, "undecided": 0}
    assert outcomes(gw) == ["not_committed"] and gw.health()["unresolved"] == 0


def two(*parcels: tuple[str, bool]) -> dict:
    return {"id": "O-1", "parcels": [{"to": {"address": a}, "label": {"printed": p}} for a, p in parcels]}


@pytest.mark.parametrize(
    ("record", "outcome"),
    [
        (two((NEW, True), (NEW, False)), "committed"),
        (two((OLD, True), (OLD, True)), "ruled_out"),
        (two((NEW, True), (OLD, False)), "undecided"),  # the label of one says nothing of the other
        (two((NEW, False), (OLD, True)), "undecided"),  # a part of the work is neither
        (two((OLD, True), (OLD, False)), "undecided"),
        (two(), "undecided"),
        ({"id": "O-1", "parcels": None}, "undecided"),
    ],
)
@run
async def test_an_order_in_two_parcels(tmp_path, monkeypatch, record, outcome):
    status = {
        "field": "parcels.to.address",
        "done": ["{address}"],
        "failed_if": {"field": "parcels.label.printed", "one_of": ["true"]},
    }
    gw, shop = parcels(tmp_path, monkeypatch, "http", how(None, looks(status=status)))
    shop.sees = record
    assert words(await ask(gw)) == told(outcome)


@pytest.mark.parametrize(
    ("trips", "outcome"),
    [
        ([{"parcels": [{"address": NEW}]}, {"parcels": [{"address": NEW}]}], "committed"),
        ([{"parcels": [{"address": NEW}]}, {}], "undecided"),  # a part without its list is not passed over
        ([{"parcels": [{"address": NEW}]}, None], "undecided"),
        ([{"parcels": [{"address": OLD, "scans": [{"at": "made"}, {"at": "printed"}]}]}], "ruled_out"),
        ([{"parcels": [{"address": OLD, "scans": [{"at": "made"}]}]}], "undecided"),
    ],
)
@run
async def test_lists_in_lists(tmp_path, monkeypatch, trips, outcome):
    ruled_out = {"field": "trips.parcels.scans.at", "one_of": ["printed", "left"]}
    status = {"field": "trips.parcels.address", "done": ["{address}"], "failed_if": ruled_out}
    gw, shop = parcels(tmp_path, monkeypatch, "http", how(None, looks(status=status)))
    shop.sees = {"id": "O-1", "trips": trips}
    assert words(await ask(gw)) == told(outcome)


@run
async def test_a_lookup_by_the_calls_key_still_needs_one_entry(tmp_path, monkeypatch):
    """Without `decides`: a first try that failed does not hide the second one that did it."""
    look = {**SHIPMENT, "status": {"field": "tries.state", "done": ["ok"], "failed": ["no"]}}
    for i, (states, outcome) in enumerate(
        [(["no", "ok"], "committed"), (["no", "no"], "not_committed"), (["no", "?"], "undecided")]
    ):
        gw, shop = parcels(tmp_path / str(i), monkeypatch, "http", how("x", look))
        shop.sees = {"id": "S-1", "tries": [{"state": s} for s in states]}
        assert words(await ask(gw)) == told(outcome)


# ------------------------------------------------------------------ other work than an address


@BOTH
@pytest.mark.parametrize(
    ("stuck", "outcome"), [((), "committed"), ((1,), "undecided"), ((0, 1), "undecided")]
)
@run
async def test_somebody_is_removed_and_a_badge_still_opens_the_door(
    tmp_path, monkeypatch, over, stuck, outcome
):
    """The directory says "removed" at once. The doors read the badges, and one of two is not enough."""
    look = {
        "tool": "lookup_badges",
        "args": {"person": "person"},
        "found": "person",
        "status": {"field": "badges.active", "done": ["false"]},
        "decides": True,
    }
    gw, shop = parcels(tmp_path, monkeypatch, over, {"remove_person": {"reconcile": look}})
    shop.stuck, shop.says = set(stuck), {"removed": True}
    a = await ask(gw, "remove_person", person="can")
    assert words(a) == told(outcome, "lookup_badges") and a.status == (200 if outcome == "committed" else 202)


# ------------------------------------------------------------------ refused before it is sent


@BOTH
@run
async def test_a_printed_label_stops_the_change_before_it_is_made(tmp_path, monkeypatch, over):
    gw, shop = parcels(tmp_path, monkeypatch, over, how(None, looks()), {"change_address": OPEN}, **FRESH)
    assert (await ask(gw)).status == 200 and shop.changes == 1
    shop.shipment = {"id": "S-1", "address": OLD, "label_printed": True}  # printed in the same session
    a = await ask(gw)
    assert a.status == 403 and shop.changes == 1
    assert "the label is printed" in json.loads(a.body)["error"]["reason"]
    for unread in (httpx.Response(503) if over == "http" else ValueError("down"), {"id": "S-1"}):
        shop.sees = unread
        assert (await ask(gw)).status == 403 and shop.changes == 1  # not known is no yes


@BOTH
@run
async def test_the_label_is_printed_between_the_check_and_the_change(tmp_path, monkeypatch, over):
    gw, shop = parcels(tmp_path, monkeypatch, over, how(None, looks()), {"change_address": OPEN}, **FRESH)
    shop.before_write = lambda: shop.shipment.update(label_printed=True)
    a = await ask(gw)
    assert shop.changes == 1 and shop.shipment["address"] == OLD
    assert words(a) == told("ruled_out") and outcomes(gw) == ["not_committed"]


# ------------------------------------------------------------------ the configuration


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"change_address": {"reconcile": {**SHIPMENT, "decides": True, "status": None}}}, "needs `status`"),
        ({"lookup_order": {"reconcile": looks()}}, "not for a GET route"),
        (
            how(None, looks(status={**SHIPMENT["status"], "failed_if": {**PRINTED, "field": "address"}})),
            "`failed`",
        ),
        (
            how(None, looks(status={**SHIPMENT["status"], "failed_if": {"field": "x", "one_of": []}})),
            "at least 1",
        ),
        (
            {
                "change_address": {
                    "secret_args": ["pin"],
                    "reconcile": looks(
                        status={**SHIPMENT["status"], "failed_if": {"field": "x", "one_of": ["{pin}"]}}
                    ),
                }
            },
            "secret arguments",
        ),
    ],
)
def test_a_setting_that_cannot_work_is_refused(tmp_path, monkeypatch, change, why):
    with pytest.raises(ConfigError, match=why):
        parcels(tmp_path, monkeypatch, "http", change)


def test_the_log_no_longer_names_a_tool_whose_record_decides(tmp_path, monkeypatch, caplog):
    parcels(tmp_path, monkeypatch, "http", how(None, looks()))
    said = next(r.getMessage() for r in caplog.records if "any good answer counts" in r.getMessage())
    assert "remove_person" in said and "change_address" not in said


def test_what_the_model_reads_says_that_something_may_have_changed():
    said = told("ruled_out")
    assert "not done" in said and "may have changed something else" in said and "again does not help" in said
    assert set(SAY_RECORD) == set(service.Found.__args__)
