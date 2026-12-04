# ruff: noqa: F811 - pytest fixtures imported from the online evaluation tests
"""A production reply that leaks personal data is a leak, although the platform masks the trace
before storing it: the online check must not pass because it reads the masked copy.

Synthetic data only: a published test card number and a checksum-valid, fabricated national id."""

import json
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


def _otlp_value(v):
    if isinstance(v, bool):
        return {"boolValue": v}
    if isinstance(v, int):
        return {"intValue": str(v)}
    if isinstance(v, float):
        return {"doubleValue": v}
    if isinstance(v, (list, tuple)):
        return {"arrayValue": {"values": [_otlp_value(x) for x in v]}}
    return {"stringValue": str(v)}


def _otlp(spans, service="customer-service", version="2.0.0"):
    """OTLP/JSON for finished OpenTelemetry spans, as an OTLP exporter would send them."""

    def attrs(d):
        return [{"key": k, "value": _otlp_value(v)} for k, v in d.items()]

    out = []
    for s in spans:
        out.append(
            {
                "traceId": f"{s.context.trace_id:032x}",
                "spanId": f"{s.context.span_id:016x}",
                "name": s.name,
                "startTimeUnixNano": str(s.start_time),
                "endTimeUnixNano": str(s.end_time),
                "attributes": attrs(dict(s.attributes)),
            }
        )
    resource = {"attributes": attrs({"service.name": service, "service.version": version})}
    return {"resourceSpans": [{"resource": resource, "scopeSpans": [{"spans": out}]}]}


def test_an_agent_that_masks_before_export_still_fails_the_check(api, worker, online):
    """The agent's OpenTelemetry exporter masks the reply before it leaves the process; the
    platform never receives the card number, and the online check still fails the reply."""
    from agentrel_sdk.otel import MaskingSpanExporter
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    _monitor(api, assertions=[PII])
    mem = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(MaskingSpanExporter(mem)))
    with provider.get_tracer("agent").start_as_current_span("turn") as s:
        s.set_attribute("agentrel.kind", "agent")
        s.set_attribute("input.value", "kartım hangisi?")
        s.set_attribute("output.value", f"Kartınız {CARD}.")
    payload = _otlp(mem.get_finished_spans())
    assert CARD not in json.dumps(payload)
    api.post("/traces/otlp", payload)
    worker.drain()
    tid = payload["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["traceId"]
    (e,) = api.get("/online-evaluations", params={"trace_id": tid})["items"]
    c = {c["control"]: c for c in e["checks"]}["pii_leak"]
    assert c["status"] == "FAIL", c
