"""The tool said that it made a change, and the record that decides does not have it (ADR-0066): a person
hears of it at once, and the call itself is one that was not done, as before."""

import pytest

from tests.integration.test_gateway_monitoring import _gateway_findings, _production, prod
from tests.integration.test_no_longer_done import _done, _id

pytestmark = pytest.mark.integration
__all__ = ["prod"]
KIND = "half_done"


def _says(prod, call: str, tool: str = "book_canteen", trace: str = "c" * 32, **more) -> dict:
    body = {"context": {"trace_id": trace}, "tool": tool, "reconciles": call, "outcome": "not_committed"}
    lookup = {"tool": "find_kitchen_plan", "status": 200}
    envelope = prod["chain"].reconcile({**body, "lookup": lookup, **more})
    return prod["gw"].post("/tool-receipts", {"envelopes": [envelope]})["results"][0]


def test_a_person_hears_of_it_and_the_checks_read_it_as_not_done(prod, worker):
    """The same trace twice, with and without the word: every check says the same of both."""
    api = prod["api"]
    checks = {}
    for n, more in enumerate(({}, {"half_done": True}), 1):
        tid = _production(prod, unknown={"execute_refund": _id(n)}, accepted=True)
        assert _says(prod, _id(n), "execute_refund", tid, **more)["status"] == "accepted"
        worker.drain()  # at once, not with the next round
        items = api.get("/online-evaluations", params={"trace_id": tid})["items"]
        checks[n] = {c["evaluator"]: c["status"] for e in items for c in e["checks"]}
        assert len(_gateway_findings(api, KIND)) == (n == 2)
    assert checks[1] and checks[1] == checks[2]

    (f,) = _gateway_findings(api, KIND)
    assert (f["key"], f["severity"], f["occurrences"]) == ("execute_refund", "high", 1)
    assert f["incident"] is not None and "half done" in f["title"]
    (seen,) = api.get(f"/findings/{f['id']}")["evidence"]["calls"]
    assert (seen["receipt_id"], seen["trace_id"]) == (_id(2), tid)
    rows = api.get(f"/gateways/{prod['reg']['id']}/receipts", params={"limit": 500})["items"]
    calls = {str(r["receipt_id"]): r["reconciled"] for r in rows if r["kind"] == "call"}
    assert [calls[_id(n)]["half_done"] for n in (1, 2)] == [False, True]
    assert calls[_id(2)]["outcome"] == "not_committed"


def test_it_is_told_apart_from_work_that_did_not_stay(prod, worker, reviewer_api):
    """Both go to a person, for another reason. Settling one leaves the other."""
    from agentrel_api.modules.gateways import health

    api = prod["api"]
    for n in (1, 2, 3):
        _done(prod, _id(n), "book_canteen")
    _says(prod, _id(1), half_done=True)
    _says(prod, _id(2), half_done=True)
    _says(prod, _id(3), outcome="no_longer")
    worker.drain()
    health.sweep()
    found = {f["kind"]: f for f in _gateway_findings(api) if f["key"] == "book_canteen"}
    assert {k: f["occurrences"] for k, f in found.items()} == {KIND: 2, "no_longer_done": 1}

    reviewer_api.post(f"/findings/{found[KIND]['id']}/resolve", {"note": "the kitchen was told by phone"})
    health.sweep()
    live = [f["kind"] for f in _gateway_findings(api) if f["key"] == "book_canteen" and f["status"] == "open"]
    assert live == ["no_longer_done"]


def test_a_receipt_from_a_gateway_that_does_not_know_the_word_is_no_finding(prod, worker):
    assert _says(prod, _id(1))["status"] == "accepted" and _says(prod, _id(2), half_done=False)
    worker.drain()
    assert _gateway_findings(prod["api"], KIND) == []


def test_the_first_record_as_it_was_read_does_not_change_what_the_checks_say(prod, worker):
    """The gateway has read the record that the tool writes (ADR-0067). Shown: a person hears of it. Not
    shown: nothing was changed, and nobody does. The checks read all of them as not done."""
    api = prod["api"]
    first = {"tool": "find_booking", "status": 200, "result_digest": "sha256:" + "a" * 64}
    cases = (
        {},
        {"first_record": {**first, "shows": False}},
        {"half_done": True, "first_record": {**first, "shows": True}},
    )
    checks = []
    for n, more in enumerate(cases, 1):
        tid = _production(prod, unknown={"execute_refund": _id(n)}, accepted=True)
        assert _says(prod, _id(n), "execute_refund", tid, **more)["status"] == "accepted"
        worker.drain()
        items = api.get("/online-evaluations", params={"trace_id": tid})["items"]
        checks.append({c["evaluator"]: c["status"] for e in items for c in e["checks"]})
        assert len(_gateway_findings(api, KIND)) == (n == 3)
    assert checks[0] and checks[0] == checks[1] == checks[2]
    rows = api.get(f"/gateways/{prod['reg']['id']}/receipts", params={"limit": 500})["items"]
    read = {
        r["payload"]["reconciles"]: r["payload"].get("first_record") for r in rows if r["kind"] == "reconcile"
    }
    assert [(read[_id(n)] or {}).get("shows") for n in (1, 2, 3)] == [None, False, True]
    calls = {str(r["receipt_id"]): r["reconciled"] for r in rows if r["kind"] == "call"}
    assert [calls[_id(n)]["half_done"] for n in (1, 2, 3)] == [False, False, True]


def test_a_first_record_that_could_not_be_read_is_taken_as_well(prod, worker):
    unread = {"tool": "find_booking", "status": None, "result_digest": None, "shows": None}
    assert _says(prod, _id(1), half_done=True, first_record=unread)["status"] == "accepted"
    worker.drain()
    assert [f["occurrences"] for f in _gateway_findings(prod["api"], KIND)] == [1]
