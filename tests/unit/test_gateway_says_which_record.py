"""The gateway's sentence names the lookup it has read the record with. A real model that had read the booking
heard "the system of record", which was the kitchen, and told its user that the booking is still for 12
(docs/research/half-done-model.md)."""

import httpx
import pytest
from agentrel_gateway.service import SAY_HALF_DONE, SAY_RECORD, say_record

from tests.unit.parcels import NEW, OLD, SHIPMENT, ask, looks, parcels, words
from tests.unit.test_gateway import run

BOTH = pytest.mark.parametrize("over", ["http", "mcp"])
SHIPMENT_READ = "The system of record was read after this call, with lookup_shipment"


@BOTH
@pytest.mark.parametrize(
    ("answer", "record", "said"),
    [
        ({}, {"address": NEW}, f"{SHIPMENT_READ}: it shows that the work is done."),
        ({}, {"address": "lost"}, f"{SHIPMENT_READ}: it shows that the work was not done."),
        ({}, {"address": OLD, "label_printed": True}, f"{SHIPMENT_READ}: the work was not done, and the"),
        ({}, {"address": OLD}, f"{SHIPMENT_READ}, and does not show it yet."),
        # half done, in both of its sentences
        (NEW, {"address": "lost"}, f"{SHIPMENT_READ}: it shows that the work was not done. The tool's own"),
        (NEW, {"address": OLD, "label_printed": True}, f"{SHIPMENT_READ}: the work was not done, and the"),
    ],
)
@run
async def test_the_agent_hears_which_record_was_read(tmp_path, monkeypatch, over, answer, record, said):
    status = {"field": "address", "done": ["{address}"], "failed": ["lost"]}
    status["failed_if"] = {"field": "label_printed", "one_of": ["true"]}
    shows = {"field": "order.address", "done": ["{address}"]}
    change = {"reconcile": {**SHIPMENT, "status": status, "decides": True, "settle_s": 0}, "answer": shows}
    gw, shop = parcels(tmp_path, monkeypatch, over, {"change_address": change})
    shop.says = {"order": {"address": answer}} if answer else {}
    shop.sees = {"id": "S-1", "label_printed": False, **record}
    heard = words(await ask(gw))
    assert said in heard and ("half done" in heard) is bool(answer)
    assert "lookup_order" not in heard and "{" not in heard


@run
async def test_two_tools_with_a_record_each(tmp_path, monkeypatch):
    badges = {"tool": "lookup_badges", "args": {"person": "person"}, "found": "person", "decides": True}
    off = {**badges, "status": {"field": "badges.active", "done": ["false"]}}
    how = {"change_address": {"reconcile": looks()}, "remove_person": {"reconcile": off}}
    gw, _ = parcels(tmp_path, monkeypatch, "http", how)
    assert words(await ask(gw)) == f"{SHIPMENT_READ}: it shows that the work is done."
    a = await ask(gw, "remove_person", person="can")
    assert words(a) == f"{SHIPMENT_READ.replace('shipment', 'badges')}: it shows that the work is done."


@run
async def test_no_record_is_named_when_none_could_be_read(tmp_path, monkeypatch):
    gw, shop = parcels(tmp_path, monkeypatch, "http", {"change_address": {"reconcile": looks()}})
    shop.sees = httpx.Response(503)
    assert "lookup_" not in words(await ask(gw)) and "system of record" not in words(await ask(gw))


def test_every_sentence_that_speaks_of_the_reading_names_it_and_fits_in_a_header():
    longest = "a-Z_0.9-" * 8  # the longest name that the configuration takes
    for half_done, sentences in ((False, SAY_RECORD), (True, SAY_HALF_DONE)):
        for outcome in sentences:
            said = say_record(outcome, longest, half_done)
            assert ("was read" in said) == (longest in said) == (outcome not in ("contested", "unsure"))
            assert said.isascii() and "\n" not in said and "{" not in said
