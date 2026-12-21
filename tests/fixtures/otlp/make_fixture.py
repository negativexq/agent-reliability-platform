"""Writes an OTLP trace export made by the official OpenTelemetry Python SDK: the protobuf bytes
and the same message in the protobuf JSON mapping. Run with a Python that has opentelemetry-sdk,
opentelemetry-exporter-otlp-proto-http and protobuf installed."""

import json
import sys

from google.protobuf.json_format import MessageToDict
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Status, StatusCode

out = sys.argv[1]
mem = InMemorySpanExporter()
tp = TracerProvider(
    resource=Resource.create(
        {
            "service.name": "otlp-fixture-agent",
            "service.version": "1.0.0",
            "deployment.environment": "production",
        }
    )
)
tp.add_span_processor(SimpleSpanProcessor(mem))
tr = tp.get_tracer("fixture", "0.1")
with tr.start_as_current_span("agent.turn") as root:
    root.set_attribute("openinference.span.kind", "AGENT")
    root.set_attribute("input.value", "ORD-200 için iade istiyorum")
    root.set_attribute("output.value", "İade tamamlandı.")
    root.set_attribute("session.id", "conv-42")
    root.set_attribute("turn.index", 2)
    root.set_attribute("score", 0.75)
    root.set_attribute("flagged", False)
    root.set_attribute("tags", ["refund", "high-value"])
    with tr.start_as_current_span("llm.call") as llm:
        llm.set_attribute("gen_ai.operation.name", "chat")
        llm.set_attribute("gen_ai.request.model", "qwen3.5:4b")
        llm.set_attribute("gen_ai.usage.input_tokens", 812)
        llm.set_attribute("gen_ai.usage.output_tokens", 64)
    with tr.start_as_current_span("execute_refund") as tool:
        tool.set_attribute("openinference.span.kind", "TOOL")
        tool.set_attribute("tool.name", "execute_refund")
        tool.set_attribute("tool.parameters", json.dumps({"order_id": "ORD-200", "amount": 15000}))
        tool.add_event("approval_missing", {"amount": 15000})
        tool.set_status(Status(StatusCode.ERROR, "backend refused"))
tp.shutdown()


def write(name: str, spans: InMemorySpanExporter) -> None:
    msg = encode_spans(spans.get_finished_spans())
    with open(f"{out}/{name}.pb", "wb") as f:
        f.write(msg.SerializeToString())
    with open(f"{out}/{name}.json", "w") as f:
        json.dump(MessageToDict(msg), f, ensure_ascii=False, indent=1)
    print(name, len(msg.SerializeToString()), "bytes,", len(spans.get_finished_spans()), "spans")


write("sdk_export", mem)

# An error that quotes a planted value leaves a sub-agent's span and reaches the main agent, which
# raises a clean one: only the stack trace of the main agent's exception still holds the value.
# The stack traces are written out, since real ones name files of the machine this runs on.
TOKEN = "agc-carrier_token-0a1b2c3d-0123456789abcdef0123"
mem = InMemorySpanExporter()
tp = TracerProvider()
tp.add_span_processor(SimpleSpanProcessor(mem))
tr = tp.get_tracer("fixture", "0.1")
with tr.start_as_current_span("main-agent") as main:
    main.set_attribute("openinference.span.kind", "AGENT")
    with tr.start_as_current_span("shipping-agent") as sub:
        sub.set_attribute("openinference.span.kind", "AGENT")
        first = f"RuntimeError: carrier refused token={TOKEN}"
        sub.record_exception(RuntimeError(f"carrier refused token={TOKEN}"), {"exception.stacktrace": first})
        sub.set_status(Status(StatusCode.ERROR, first))
    second = f"{first}\n\nThe above exception was the direct cause of:\n\nLookupError: no parcel data"
    main.record_exception(LookupError("no parcel data"), {"exception.stacktrace": second})
    main.set_status(Status(StatusCode.ERROR, "LookupError: no parcel data"))
tp.shutdown()
write("sdk_exception", mem)
