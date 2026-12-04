"""An agent instrumented with OpenTelemetry can mask personal data before its spans leave the
process (MaskingSpanExporter), and the platform reads what was masked from the span.

Synthetic data only: a published test card number, a checksum-valid but fabricated national
id and a documentation IBAN."""

import json

from agentrel_api.modules.tracing.normalize import normalize_span
from agentrel_sdk.masking import pii_masker
from agentrel_sdk.otel import MaskingSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

CARD, TCKN, IBAN = "4111111111111111", "10000000146", "TR330006100519786457841326"


def exported(**kw):
    mem = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(MaskingSpanExporter(mem, **kw)))
    with provider.get_tracer("t").start_as_current_span(f"lookup {TCKN}") as s:
        s.set_attribute("input.value", f"kimlik {TCKN}")
        s.set_attribute("output.value", f"Kartınız {CARD}")
        s.set_attribute("customer.national_id", int(TCKN))
        s.set_attribute("payout.ibans", [IBAN, "none"])
        s.set_attribute("order.total", 1200)
        s.add_event("tool_result", {"iban": IBAN})
    (span,) = mem.get_finished_spans()
    return span


def test_spans_leave_the_process_masked_with_a_record_of_what_was_masked():
    span = exported()
    sent = json.dumps(
        {"n": span.name, "a": dict(span.attributes), "e": [dict(e.attributes) for e in span.events]}
    )
    assert CARD not in sent and TCKN not in sent and IBAN not in sent
    a = span.attributes
    assert a["output.value"] == f"Kartınız {'*' * 12}{CARD[-4:]}" and a["order.total"] == 1200
    assert a["customer.national_id"] == "[TR_NATIONAL_ID]" and a["payout.ibans"][1] == "none"
    marks = {(m["path"], m["type"]) for m in json.loads(a["agentrel.redactions"])}
    assert marks == {
        ("name", "tr_national_id"),
        ("attributes.input.value", "tr_national_id"),
        ("attributes.output.value", "credit_card"),
        ("attributes.customer.national_id", "tr_national_id"),
        ("attributes.payout.ibans[0]", "iban"),
        ("events[0].attributes.iban", "iban"),
    }
    # the span keeps its identity and timing
    assert span.context.trace_id and span.start_time and span.end_time


def test_a_custom_mask_and_the_platform_reads_the_json_markers():
    span = exported(mask=pii_masker(["credit_card"]))
    assert TCKN in span.attributes["input.value"]  # only cards were asked for
    stored = normalize_span(
        {
            "trace_id": "a" * 32,
            "span_id": "b" * 16,
            "name": span.name,
            "start_time": "2026-01-01T00:00:00Z",
            "attributes": dict(span.attributes),
        }
    )
    marks = stored["attributes"]["agentrel.redactions"]
    assert isinstance(marks, list)
    assert ("attributes.output.value", "credit_card") in {(m["path"], m["type"]) for m in marks}
    assert TCKN not in json.dumps(stored, default=str)  # the platform still masks what the agent left
