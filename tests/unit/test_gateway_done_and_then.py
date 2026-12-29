"""Races around a call that is done: what the agent hears, what is signed, and what the customer has in the
end. Where the two differ it is a known limit, kept here so that nobody takes it for solved, and so that a fix
shows. The first three were such limits (ADR-0063) until ADR-0064."""

import asyncio
import time
from typing import Any

import httpx
import pytest
from agentrel_gateway.service import SAY_RECORD

from tests.unit.parcels import OLD, ask, done, looks, outcomes, parcels, words
from tests.unit.test_gateway import run

X, Y = "Papatya Yolu 1, Bursa", "Menekse Sokak 9, Adana"
DECIDES = {"change_address": {"reconcile": looks()}}


async def to(gw, address: str, session: str = "s") -> str:
    a = await ask(gw, session=session, order_id="O-1", address=address)
    return next((k for k, v in SAY_RECORD.items() if v == words(a)), str(a.status))


async def later(gw) -> None:
    gw._looked.clear()
    await gw.reconcile()


@run
async def test_the_first_try_arrives_after_the_second(tmp_path, monkeypatch):
    """The answer to X is lost, the customer wants Y, and then X arrives. The parcel goes to X, and only that
    call is signed as done."""
    gw, shop = parcels(tmp_path, monkeypatch, "http", DECIDES)
    use, held = shop.use, []

    async def slow(tool: str, args: dict[str, Any]) -> Any:
        if tool == "change_address" and not held:
            held.append(args["address"])
            raise httpx.ReadTimeout("lost")
        return await use(tool, args)

    shop.use = slow
    assert [await to(gw, X), await to(gw, Y)] == ["504", "contested"]
    shop.shipment["address"] = held[0]
    await later(gw)
    assert outcomes(gw) == [] and shop.shipment["address"] == X  # not yet: Y is as open
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 61)
    await later(gw)
    assert outcomes(gw) == ["committed"] and done(gw) == [X]


@run
async def test_another_system_writes_the_old_value_back(tmp_path, monkeypatch):
    gw, shop = parcels(tmp_path, monkeypatch, "http", DECIDES)
    assert await to(gw, X) == "committed"
    shop.shipment["address"] = OLD  # a nightly import
    await later(gw)
    assert outcomes(gw) == ["committed"]  # without `look_again_s` nobody looks again after a yes


@run
async def test_there_and_back_with_a_copy_that_lags(tmp_path, monkeypatch):
    """X, and then "leave it as it was". The label has X on it, the copy still shows the old address."""
    gw, shop = parcels(tmp_path, monkeypatch, "http", DECIDES)
    shop.sees = dict(shop.shipment)
    assert await to(gw, X) == "undecided"
    shop.shipment["label_printed"] = True
    assert await to(gw, OLD) == "contested" and shop.shipment["address"] == X


@run
async def test_a_no_that_becomes_possible_again(tmp_path, monkeypatch):
    """Somebody voids the label and prints a new one. Wrong in the harmless direction."""
    gw, shop = parcels(tmp_path, monkeypatch, "http", DECIDES)
    shop.shipment["label_printed"] = True
    assert await to(gw, X) == "ruled_out"
    shop.shipment["address"] = X
    await later(gw)
    assert outcomes(gw) == ["not_committed"]


@pytest.mark.parametrize("by", ["order", "key"])
@run
async def test_two_agents_refund_and_one_is_paid(tmp_path, monkeypatch, by):
    """Looked up by the order, both hear "done": the state is there. By the call's own key, one does."""
    paid: list[dict[str, Any]] = []
    status = {"field": "paid.address", "done": ["{address}"]}
    args = {"order_id": "order_id"} if by == "order" else {"order_id": "key"}
    look = {"tool": "lookup_order", "args": args, "found": "id", "status": status, "decides": True}
    gw, shop = parcels(tmp_path, monkeypatch, "http", {"change_address": {"reconcile": look}})

    async def use(tool: str, args: dict[str, Any]) -> Any:
        if tool == "lookup_order":
            mine = [p for p in paid if args["order_id"] in (p["order_id"], p["key"])]
            return {"id": "O-1", "paid": mine}
        if not paid:  # the bank takes one, and answers the other as if it had
            paid.append(args)
        return {}

    shop.use = use
    calls = [ask(gw, session=k, order_id="O-1", address="100 TRY", key=k) for k in ("k-1", "k-2")]
    heard = [words(a) for a in await asyncio.gather(*calls)]
    assert len(paid) == 1
    assert heard.count(SAY_RECORD["committed"]) == (2 if by == "order" else 1)


@run
async def test_two_people_at_the_same_moment(tmp_path, monkeypatch):
    """Both have written before either is looked up. Nobody hears a firm yes, and the one whose address stayed
    is signed as done."""
    gw, shop = parcels(tmp_path, monkeypatch, "http", DECIDES)
    use, both = shop.use, asyncio.Barrier(2)

    async def together(tool: str, args: dict[str, Any]) -> Any:
        out = await use(tool, args)
        if tool == "change_address":
            await both.wait()
        return out

    shop.use = together
    heard = dict(zip((X, Y), await asyncio.gather(to(gw, X, "s1"), to(gw, Y, "s2")), strict=True))
    stayed = shop.shipment["address"]
    assert heard.pop(stayed) == "contested" and list(heard.values()) == ["undecided"]
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 61)
    await later(gw)
    assert outcomes(gw) == ["committed"] and done(gw) == [stayed]
