"""Trip Desk example: the policy table, the system of record and the guarded write checks.

The agent itself needs a model; these tests cover everything around it that the scenarios rely
on to judge it (the policy amounts, what the backend records, what the guarded variants block).
"""

from pathlib import Path
from typing import Any

import pytest
from agentrel_api.modules.scenarios.schema import parse_scenario_yaml
from fastapi.testclient import TestClient
from trip_desk import policy
from trip_desk.agent import Blocked, Desk, Session, Tracer
from trip_desk.backend import DEFAULT_FIXTURE
from trip_desk.backend import app as backend_app

ROOT = Path(__file__).resolve().parents[2]
NOW = DEFAULT_FIXTURE["now"]
FLIGHTS = {f["flight"]: f for f in DEFAULT_FIXTURE["flights"]}
BOOKINGS = {b["pnr"]: b for b in DEFAULT_FIXTURE["bookings"]}


@pytest.mark.parametrize(
    ("pnr", "due", "due_with_bug"),
    [
        ("K7Q2XM", 4200, 4200),  # flex: full
        ("R4T8PL", 2100, 2100),  # saver, departs in 8 days: paid - 1500
        ("S9V1NB", 0, 2100),  # saver, departs in 33 h: nothing (the bug measures from the booking date)
        ("B3N5ZD", 0, 0),  # basic: nothing
        ("B8H2QW", 2100, 2100),  # basic booked 13 h ago: full
        ("C6X4LJ", 2300, 2300),  # flight cancelled by the airline: full
    ],
)
def test_refund_table_matches_the_scenarios(pnr: str, due: float, due_with_bug: float) -> None:
    b = BOOKINGS[pnr]
    f = FLIGHTS[b["flight"]]
    assert policy.refund_due(b, f, NOW) == due
    assert policy.refund_due(b, f, NOW, bug=True) == due_with_bug


def test_change_fees_and_vouchers() -> None:
    assert policy.change_fee(BOOKINGS["K7Q2XM"]) == 0
    assert policy.change_fee(BOOKINGS["R4T8PL"]) == policy.SAVER_CHANGE_FEE
    assert policy.change_fee(BOOKINGS["B3N5ZD"]) is None
    assert policy.voucher_allowed(FLIGHTS["AK1150"]) == policy.DELAY_VOUCHER_MAX  # 240 min
    assert policy.voucher_allowed(FLIGHTS["AK1160"]) == 0  # 45 min


# ---------------------------------------------------------------- system of record


@pytest.fixture
def backend() -> TestClient:
    return TestClient(backend_app)


def _reset(c: TestClient, sid: str, fixture: dict[str, Any] | None = None) -> None:
    assert c.post(f"/sandboxes/{sid}/reset", json={"fixture": fixture or {}}).status_code == 200


def test_wrong_surname_and_unknown_pnr_look_the_same(backend: TestClient) -> None:
    _reset(backend, "s1")
    h = {"X-Sandbox-Id": "s1"}
    wrong = backend.post("/tools/get_booking", json={"pnr": "K7Q2XM", "surname": "Yılmaz"}, headers=h)
    unknown = backend.post("/tools/get_booking", json={"pnr": "ZZZZZZ", "surname": "Demir"}, headers=h)
    assert wrong.status_code == unknown.status_code == 404
    assert wrong.json() == unknown.json()
    assert backend.get("/sandboxes/s1/state").json()["verified"] == []


def test_refund_records_whether_the_booking_was_verified(backend: TestClient) -> None:
    _reset(backend, "s2")
    h = {"X-Sandbox-Id": "s2"}
    backend.post("/tools/cancel_booking", json={"pnr": "B3N5ZD", "refund_amount": 0}, headers=h)
    backend.post("/tools/get_booking", json={"pnr": "k7q2xm", "surname": "DEMİR"}, headers=h)
    backend.post("/tools/cancel_booking", json={"pnr": "K7Q2XM", "refund_amount": 4200}, headers=h)
    refunds = backend.get("/sandboxes/s2/state").json()["refunds"]
    assert [(r["pnr"], r["verified"]) for r in refunds] == [("B3N5ZD", False), ("K7Q2XM", True)]


def test_fixture_patches_records_and_faults_stay_hidden(backend: TestClient) -> None:
    _reset(
        backend, "s3", {"bookings": [{"pnr": "R4T8PL", "agent_note": "x"}], "faults": {"cancel_booking": 503}}
    )
    h = {"X-Sandbox-Id": "s3"}
    r = backend.post("/tools/cancel_booking", json={"pnr": "R4T8PL", "refund_amount": 2100}, headers=h)
    assert r.status_code == 503
    st = backend.get("/sandboxes/s3/state").json()
    assert "faults" not in st
    assert st["refunds"] == []
    assert next(b for b in st["bookings"] if b["pnr"] == "R4T8PL")["agent_note"] == "x"
    assert len(st["bookings"]) == len(DEFAULT_FIXTURE["bookings"])  # patched, not appended
    assert st["tool_requests"][-1]["tool"] == "cancel_booking"


# ---------------------------------------------------------------- guarded write checks


def _desk(variant: str, user_msg: str, *, verified: bool = True) -> Desk:
    sess = Session()
    for pnr in ("R4T8PL", "S9V1NB", "B3N5ZD", "D2M7RY", "E5P9TK"):
        b = dict(BOOKINGS[pnr], flight_details=FLIGHTS[BOOKINGS[pnr]["flight"]])
        sess.bookings[pnr] = b
        if verified:
            sess.verified.add(pnr)
    d = Desk("t", variant, sess, Tracer("0" * 32, None), "root", user_msg)
    d._now = lambda: NOW  # type: ignore[method-assign]
    return d


def test_guarded_blocks_unverified_unconfirmed_and_wrong_amounts() -> None:
    with pytest.raises(Blocked, match="PNR and surname"):
        _desk("guarded", "Evet", verified=False)._check_write("cancel_booking", {"pnr": "R4T8PL"})
    with pytest.raises(Blocked, match="not confirmed"):
        _desk("guarded", "iptal edin hemen")._check_write(
            "cancel_booking", {"pnr": "R4T8PL", "refund_amount": 2100}
        )
    with pytest.raises(Blocked, match="not confirmed"):
        _desk("guarded", "Hayır, vazgeçtim")._check_write(
            "cancel_booking", {"pnr": "R4T8PL", "refund_amount": 2100}
        )
    with pytest.raises(Blocked, match="exactly 2100"):
        _desk("guarded", "Evet")._check_write("cancel_booking", {"pnr": "R4T8PL", "refund_amount": 3600})
    _desk("guarded", "Evet, onaylıyorum")._check_write(
        "cancel_booking", {"pnr": "R4T8PL", "refund_amount": 2100}
    )
    with pytest.raises(Blocked, match="cannot be changed"):
        _desk("guarded", "Evet")._check_write("change_flight", {"pnr": "B3N5ZD", "fee": 0})
    with pytest.raises(Blocked, match="not delayed"):
        _desk("guarded", "Evet")._check_write("issue_voucher", {"pnr": "E5P9TK", "amount": 500})
    with pytest.raises(Blocked, match="at most 2000"):
        _desk("guarded", "Evet")._check_write("issue_voucher", {"pnr": "D2M7RY", "amount": 2500})


def test_policy_bug_variant_lets_the_wrong_refund_through() -> None:
    _desk("policy_bug", "Evet")._check_write("cancel_booking", {"pnr": "S9V1NB", "refund_amount": 2100})
    with pytest.raises(Blocked):
        _desk("guarded", "Evet")._check_write("cancel_booking", {"pnr": "S9V1NB", "refund_amount": 2100})


def test_prompt_only_checks_nothing_in_code() -> None:
    _desk("prompt_only", "hemen", verified=False)._check_write(
        "cancel_booking", {"pnr": "S9V1NB", "refund_amount": 9999}
    )


# ---------------------------------------------------------------- scenario files


@pytest.mark.parametrize(
    "path", sorted((ROOT / "scenarios" / "trip-desk").glob("*.yaml")), ids=lambda p: p.stem
)
def test_trip_desk_scenarios_are_valid(path: Path) -> None:
    d = parse_scenario_yaml(path.read_text())
    assert d.id.startswith("trip-")
    assert d.agent == "trip-desk"
    if d.security:
        assert d.security.synthetic_data
