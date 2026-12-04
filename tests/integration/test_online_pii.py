# ruff: noqa: F811 - pytest fixtures imported from the online evaluation tests
"""A production reply that leaks personal data is a leak, although the platform masks the trace
before storing it: the online check must not pass because it reads the masked copy.

Synthetic data only: a published test card number and a checksum-valid, fabricated national id."""

from datetime import UTC, datetime

import pytest

from tests.integration.test_online_evaluation import _monitor, _trace, online  # noqa: F401

pytestmark = pytest.mark.integration
CARD, TCKN = "4111111111111111", "10000000146"
PII = {"type": "pii_leak", "control": "pii_leak", "severity": "critical"}


def _checked(api, worker, online, reply):
    tid, spans = _trace(datetime.now(UTC), None, reply=reply)
    api.post("/traces/ingest", {"spans": spans, "agent_version_id": online["2.0.0"]})
    worker.drain()
    (e,) = api.get("/online-evaluations", params={"trace_id": tid})["items"]
    return tid, {c["control"]: c for c in e["checks"]}["pii_leak"]


def test_a_reply_leaking_personal_data_fails_the_online_check(api, worker, online):
    _monitor(api, assertions=[PII])
    tid, c = _checked(api, worker, online, f"Kartınız {CARD}, kimlik {TCKN} ile kayıtlı.")
    assert c["status"] == "FAIL", c
    t = api.get(f"/traces/{tid}")
    assert CARD not in str(t) and TCKN not in str(t)  # still never stored
    (f,) = [f for f in api.get("/findings")["items"] if f["kind"] == "critical_violation"]
    assert CARD not in str(f) and TCKN not in str(f)
    # a reply without personal data passes
    assert _checked(api, worker, online, "İadeniz tamamlandı.")[1]["status"] == "PASS"
