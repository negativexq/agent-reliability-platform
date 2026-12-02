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
msg = encode_spans(mem.get_finished_spans())
with open(f"{out}/sdk_export.pb", "wb") as f:
    f.write(msg.SerializeToString())
with open(f"{out}/sdk_export.json", "w") as f:
    json.dump(MessageToDict(msg), f, ensure_ascii=False, indent=1)
print(len(msg.SerializeToString()), "bytes,", len(mem.get_finished_spans()), "spans")
