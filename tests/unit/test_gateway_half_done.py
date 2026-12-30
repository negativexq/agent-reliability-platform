"""The tool says that it made the change, and the record that decides does not have it (ADR-0066): the work is
half done, the agent hears so, and the signed receipt says it for a person to put it right."""

import asyncio

import httpx
import pytest
from agentrel_gateway import ToolGateway, load_config
from agentrel_gateway.service import SAY_HALF_DONE, SAY_RECORD

from tests.unit.parcels import (
    NEW,
    OLD,
    PRINTED,
    SHIPMENT,
    Http,
    ask,
    looks,
    outcomes,
    over_mcp,
    parcels,
    signed,
    words,
)
from tests.unit.test_gateway import run

BOTH = pytest.mark.parametrize("over", ["http", "mcp"])
SHOWS = {"field": "order.address", "done": ["{address}"]}


def order(address=NEW) -> dict:
    return {"order": {"id": "O-1", "address": address}}


def tool(answer=SHOWS, **status) -> dict:
    look = looks(status={**SHIPMENT["status"], "failed_if": PRINTED, **status}, settle_s=0)
    return {"change_address": {"reconcile": look, **({"answer": answer} if answer else {})}}


def half(gw: ToolGateway) -> list[bool]:
    return [bool(p.get("half_done")) for p in signed(gw) if p.get("kind") == "reconcile"]


@BOTH
@run
async def test_the_order_has_the_new_address_and_the_parcel_has_not(tmp_path, monkeypatch, over):
    gw, shop = parcels(tmp_path, monkeypatch, over, tool())
    shop.says = order()
    shop.before_write = lambda: shop.shipment.update(label_printed=True)
    a = await ask(gw)
    assert words(a) == SAY_HALF_DONE["ruled_out"] and a.status == (422 if over == "http" else 200)
    assert outcomes(gw) == ["not_committed"] and half(gw) == [True]


@pytest.mark.parametrize(
    ("says", "record", "outcome"),
    [
        # the tool's answer does not show the change: nobody knows whether another record has it
        ({}, {"address": OLD, "label_printed": True}, "ruled_out"),
        (order(OLD), {"address": OLD, "label_printed": True}, "ruled_out"),
        (order(None), {"address": OLD, "label_printed": True}, "ruled_out"),
        # one of two has it: the tool itself does not say that all of the work is done
        (
            {"order": [{"address": NEW}, {"address": OLD}]},
            {"address": OLD, "label_printed": True},
            "ruled_out",
        ),
        ({}, {"address": "lost", "label_printed": False}, "not_committed"),
        # the record says that it is done
        (order(), {"address": NEW, "label_printed": True}, "committed"),
        # not decided is not half done
        (order(), {"address": OLD, "label_printed": False}, "undecided"),
    ],
)
@run
async def test_everything_else_is_said_as_before(tmp_path, monkeypatch, says, record, outcome):
    gw, shop = parcels(tmp_path, monkeypatch, "http", tool(failed=["lost"]))
    shop.says, shop.sees = says, {"id": "S-1", **record}
    assert words(await ask(gw)) == SAY_RECORD[outcome]
    assert not any(half(gw)) and all("half_done" not in p for p in signed(gw))


@run
async def test_a_202_shows_only_what_is_planned(tmp_path, monkeypatch):
    gw, shop = parcels(tmp_path, monkeypatch, "http", tool())
    shop.says, shop.shipment["label_printed"] = httpx.Response(202, json=order()), True
    await ask(gw)
    await gw.reconcile()
    assert outcomes(gw) == ["not_committed"] and half(gw) == [False]


@run
async def test_without_answer_in_the_configuration_the_gateway_does_not_know(tmp_path, monkeypatch):
    gw, shop = parcels(tmp_path, monkeypatch, "http", tool(answer=None))
    shop.says, shop.shipment["label_printed"] = order(), True
    assert words(await ask(gw)) == SAY_RECORD["ruled_out"] and half(gw) == [False]


@BOTH
@run
async def test_found_out_later_and_after_a_restart(tmp_path, monkeypatch, over):
    """The record cannot be read at first. What the answer had shown is still known when it can."""
    gw, shop = parcels(tmp_path, monkeypatch, over, tool())
    shop.says, shop.sees = order(), httpx.Response(503) if over == "http" else ValueError("down")
    assert (await ask(gw)).status == 202 and half(gw) == []
    again = ToolGateway(
        load_config(tmp_path / "gateway.yaml"), upstream_transport=Http(shop), mcp_transport=over_mcp(shop)
    )
    shop.sees, shop.shipment = None, {"id": "S-1", "address": OLD, "label_printed": True}
    await again.reconcile()
    assert outcomes(again) == ["not_committed"] and half(again) == [True]


@BOTH
@run
async def test_a_person_is_gone_from_the_directory_and_the_badges_open_the_doors(tmp_path, monkeypatch, over):
    held = {"field": "legal_hold", "one_of": ["true"], "message": "the account is under a legal hold"}
    look = {
        "tool": "lookup_badges",
        "args": {"person": "person"},
        "found": "person",
        "status": {"field": "badges.active", "done": ["false"], "failed_if": held},
        "decides": True,
    }
    how = {"remove_person": {"reconcile": look, "answer": {"field": "removed", "done": ["true"]}}}
    gw, shop = parcels(tmp_path, monkeypatch, over, how)
    shop.stuck, shop.badges["legal_hold"], shop.says = {0, 1}, True, {"removed": True}
    a = await ask(gw, "remove_person", person="can")
    assert words(
        a
    ) == f"{SAY_HALF_DONE['ruled_out']} The reason: the account is under a legal hold." and half(gw) == [True]


@run
async def test_a_record_that_says_failed_differs_from_the_answer_as_well(tmp_path, monkeypatch):
    """Nothing is too late here: the ledger has the refund as failed, and the shop as paid."""
    gw, shop = parcels(tmp_path, monkeypatch, "http", tool(failed=["lost"]))
    shop.says, shop.sees = order(), {"id": "S-1", "address": "lost", "label_printed": False}
    assert words(await ask(gw)) == SAY_HALF_DONE["not_committed"] and half(gw) == [True]


@run
async def test_the_same_record_read_twice_is_not_two_records(tmp_path, monkeypatch):
    """Without `decides` the answer is enough, and the lookup is for what is contested: another call asked for
    another address and has had no answer. What replaced the change is then no second record."""
    how = tool()
    del how["change_address"]["reconcile"]["decides"]
    how["change_address"]["reconcile"]["settle_s"] = 0.3
    gw, shop = parcels(tmp_path, monkeypatch, "http", how)
    shop.says = httpx.ReadTimeout("slow")
    await ask(gw, order_id="O-1", address="Third street 3")
    shop.says, shop.sees = order(), httpx.Response(503)
    assert words(await ask(gw)) == SAY_RECORD["contested"]
    shop.sees = {"id": "S-1", "address": OLD, "label_printed": True}
    await asyncio.sleep(0.4)
    await gw.reconcile()
    assert "not_committed" in outcomes(gw) and not any(half(gw))
