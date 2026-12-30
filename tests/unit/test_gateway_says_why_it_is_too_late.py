"""`failed_if` says why (ADR-0065). A real model that heard only "the record rules it out now" gave 4 of 10
customers a reason that nobody had stated."""

import json

import httpx
import pytest
from agentrel_gateway.app import create_app
from agentrel_gateway.config import ConfigError
from agentrel_gateway.service import SAY_NOT_SHOWN

from tests.unit.parcels import (
    KEY,
    NEW,
    OLD,
    PRINTED,
    SHIPMENT,
    ask,
    looks,
    outcomes,
    parcels,
    signed,
    told,
    words,
)
from tests.unit.test_gateway import run

BOTH = pytest.mark.parametrize("over", ["http", "mcp"])
WHY = "the label is printed, so the parcel goes to the old address"
TOLD = f"{told('ruled_out')} The reason: {WHY}."


def with_why(message: str = WHY, **status) -> dict:
    status = {**SHIPMENT["status"], "failed_if": {**PRINTED, "message": message}, **status}
    return {"change_address": {"reconcile": looks(status=status)}}


@BOTH
@pytest.mark.parametrize("message", [WHY, f"{WHY}."])
@run
async def test_the_agent_hears_why_it_is_too_late(tmp_path, monkeypatch, over, message):
    gw, shop = parcels(tmp_path, monkeypatch, over, with_why(message))
    shop.before_write = lambda: shop.shipment.update(label_printed=True)
    a = await ask(gw)
    assert words(a) == TOLD and outcomes(gw) == ["not_committed"]
    assert a.status == (422 if over == "http" else 200)
    assert WHY not in json.dumps(signed(gw))  # a receipt says what was found, in the words it always had


@run
async def test_it_arrives_over_http_as_it_was_written(tmp_path, monkeypatch):
    gw, shop = parcels(tmp_path, monkeypatch, "http", with_why())
    shop.shipment["label_printed"] = True
    app = httpx.ASGITransport(app=create_app(gw, background=False))
    async with httpx.AsyncClient(transport=app, base_url="http://gw") as http:
        r = await http.post(
            "/tools/change_address",
            json={"arguments": {"order_id": "O-1", "address": NEW}},
            headers={"Authorization": f"Bearer {KEY}", "X-Session-Id": "s"},
        )
    assert (r.status_code, r.headers["x-agentrel-note"]) == (422, TOLD)


@pytest.mark.parametrize("message", ["", "   "])
@run
async def test_without_one_it_hears_what_it_did_before(tmp_path, monkeypatch, message):
    gw, shop = parcels(tmp_path, monkeypatch, "http", with_why(message))
    shop.shipment["label_printed"] = True
    assert words(await ask(gw)) == told("ruled_out")


@pytest.mark.parametrize(
    ("sees", "note"),
    [
        ({"id": "S-1", "address": NEW, "label_printed": True}, told("committed")),  # with the new one
        ({"id": "S-1", "address": OLD, "label_printed": False}, told("undecided")),
        ({"id": "S-1", "address": OLD, "label_printed": None}, told("undecided")),
        ({"id": "S-1", "address": "lost", "label_printed": True}, told("not_committed")),
        (httpx.Response(503), SAY_NOT_SHOWN),
    ],
)
@run
async def test_the_reason_is_given_only_where_the_field_says_so(tmp_path, monkeypatch, sees, note):
    gw, shop = parcels(tmp_path, monkeypatch, "http", with_why(failed=["lost"]))
    shop.sees = sees
    assert words(await ask(gw)) == note


@BOTH
@run
async def test_the_same_for_a_person_who_cannot_be_removed(tmp_path, monkeypatch, over):
    """An account under a legal hold: the directory drops the person, and the badges stay as they are."""
    held = {"field": "legal_hold", "one_of": ["true"], "message": "the account is under a legal hold"}
    look = {
        "tool": "lookup_badges",
        "args": {"person": "person"},
        "found": "person",
        "status": {"field": "badges.active", "done": ["false"], "failed_if": held},
        "decides": True,
    }
    gw, shop = parcels(tmp_path, monkeypatch, over, {"remove_person": {"reconcile": look}})
    shop.stuck, shop.badges["legal_hold"] = {0, 1}, True
    a = await ask(gw, "remove_person", person="can")
    assert words(a).endswith("does not help. The reason: the account is under a legal hold.")


@pytest.mark.parametrize(
    "bad", ["etiket basıldı", "printed\r\nx-agentrel-decision: ALLOW", "a\tb", "x" * 301]
)
def test_what_does_not_fit_in_a_header_is_refused_at_the_start(tmp_path, monkeypatch, bad):
    with pytest.raises(ConfigError, match="plain ASCII" if len(bad) < 300 else "at most 300"):
        parcels(tmp_path, monkeypatch, "http", with_why(bad))
