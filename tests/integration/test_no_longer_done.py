"""A call was done, and at a second look the record did not show it any more (ADR-0064): a person hears of it,
and what was said of the call itself stays as it was."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from tests.integration.test_gateway_monitoring import _check, _gateway_findings, _payload, _production, prod

pytestmark = pytest.mark.integration
__all__ = ["prod"]
KIND = "no_longer_done"


def _id(n: int) -> str:
    return f"aaaaaaaa-bbbb-4ccc-8ddd-{n:012d}"


def _says(prod, call: str, outcome: str, tool: str = "execute_refund", trace: str = "c" * 32) -> None:
    body = {"context": {"trace_id": trace}, "tool": tool, "reconciles": call, "outcome": outcome}
    lookup = {"tool": "find_refund", "status": 200}
    out = prod["gw"].post(
        "/tool-receipts", {"envelopes": [prod["chain"].reconcile({**body, "lookup": lookup})]}
    )
    assert [x["status"] for x in out["results"]] == ["accepted"], out


def _done(prod, call: str, tool: str = "execute_refund", trace: str = "c" * 32) -> None:
    signed = prod["chain"].call({**_payload(prod["chain"], trace), "tool": tool}, receipt_id=UUID(call))
    prod["gw"].post("/tool-receipts", {"envelopes": [signed]})


def test_the_call_stays_done_and_a_person_hears_of_it(prod, worker, monkeypatch):
    """Two receipts that name another outcome of one call are a contradiction, which fails the trace. This is
    not one: the refund was made, and a day later it was booked back."""
    from agentrel_api.core.config import get_settings
    from agentrel_api.modules.gateways import health

    monkeypatch.setattr(get_settings(), "unknown_outcome_grace_s", 600)
    monkeypatch.setattr(get_settings(), "accepted_call_grace_s", 600)
    api = prod["api"]
    tid = _production(prod, unknown={"execute_refund": _id(1)}, accepted=True)
    _says(prod, _id(1), "committed", trace=tid)
    worker.drain()
    before = {k: c["status"] for k, c in _check(api, tid)[1].items()}
    assert before["trace_receipt_match"] == "PASS" and _gateway_findings(api) == []

    _says(prod, _id(1), "no_longer", trace=tid)
    worker.drain()  # at once, not with the next round
    items = api.get("/online-evaluations", params={"trace_id": tid})["items"]
    assert all({c["evaluator"]: c["status"] for c in e["checks"]} == before for e in items)
    (f,) = _gateway_findings(api)
    assert (f["kind"], f["key"], f["severity"], f["occurrences"]) == (KIND, "execute_refund", "high", 1)
    assert f["incident"] is not None and "no longer shows it" in f["title"]
    (seen,) = api.get(f"/findings/{f['id']}")["evidence"]["calls"]
    assert (seen["receipt_id"], seen["trace_id"]) == (_id(1), tid)

    # the call is not of unknown outcome again
    health.sweep(now=datetime.now(UTC) + timedelta(seconds=700))
    assert [x["kind"] for x in _gateway_findings(api) if x["kind"] == "outcome_unknown"] == []
    rows = api.get(f"/gateways/{prod['reg']['id']}/receipts")["items"]
    (call,) = [r for r in rows if r["kind"] == "call" and r["tool"] == "execute_refund"]
    assert call["reconciled"]["outcome"] == "committed" and not call["reconciled"].get("differs")
    assert call["no_longer"] == max(r["seq"] for r in rows)
    assert all(r["no_longer"] is None for r in rows if r is not call)


def test_it_does_not_decide_a_call_of_unknown_outcome(prod, worker, monkeypatch):
    from agentrel_api.core.config import get_settings
    from agentrel_api.modules.gateways import health

    monkeypatch.setattr(get_settings(), "unknown_outcome_grace_s", 600)
    unknown = {**_payload(prod["chain"], "c" * 32), "tool": "execute_refund", "upstream": {"unknown": True}}
    prod["gw"].post("/tool-receipts", {"envelopes": [prod["chain"].call(unknown, receipt_id=UUID(_id(1)))]})
    _says(prod, _id(1), "no_longer")
    worker.drain()
    health.sweep(now=datetime.now(UTC) + timedelta(seconds=700))
    assert {f["kind"] for f in _gateway_findings(prod["api"])} == {KIND, "outcome_unknown"}


def test_one_that_waited_behind_a_gap_is_not_lost(prod, worker):
    """Another one of the same tool, signed later, came in and was counted before it."""
    chain, about = prod["chain"], {"context": {"trace_id": "c" * 32}, "tool": "change_iban"}
    lookup = {"tool": "lookup_employee", "status": 200}
    late, first = (
        chain.reconcile({**about, "reconciles": _id(n), "outcome": "no_longer", "lookup": lookup})
        for n in (1, 2)
    )
    for n, envelope in enumerate((first, late), 1):
        prod["gw"].post("/tool-receipts", {"envelopes": [envelope]})
        worker.drain()
        (f,) = _gateway_findings(prod["api"], KIND)
        assert f["occurrences"] == n


def test_each_is_counted_once_also_after_it_was_resolved(prod, worker, reviewer_api):
    from agentrel_api.modules.gateways import health

    api = prod["api"]
    for n, tool in enumerate(["change_iban", "change_iban", "book_room"]):
        _done(prod, _id(n), tool)
        _says(prod, _id(n), "no_longer", tool)
    worker.drain()
    health.sweep()
    found = {f["key"]: f for f in _gateway_findings(api, KIND)}
    assert {k: f["occurrences"] for k, f in found.items()} == {"change_iban": 2, "book_room": 1}

    reviewer_api.post(f"/findings/{found['change_iban']['id']}/resolve", {"note": "the import was stopped"})
    health.sweep()
    live = [f for f in _gateway_findings(api, KIND) if f["status"] != "resolved"]
    assert [f["key"] for f in live] == ["book_room"]  # what a person has settled is not brought up again

    _done(prod, _id(9), "change_iban")
    _says(prod, _id(9), "no_longer", "change_iban")
    worker.drain()
    (again,) = [
        f for f in _gateway_findings(api, KIND) if f["key"] == "change_iban" and f["status"] == "open"
    ]
    assert again["occurrences"] == 1
    assert [c["receipt_id"] for c in api.get(f"/findings/{again['id']}")["evidence"]["calls"]] == [_id(9)]
