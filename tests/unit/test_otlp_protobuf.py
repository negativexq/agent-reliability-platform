"""OTLP/HTTP protobuf: the export of the official OpenTelemetry Python SDK decodes to exactly the
spans its protobuf JSON mapping gives (fixture made by tests/fixtures/otlp/make_fixture.py)."""

import json
from pathlib import Path

import pytest
from agentrel_api.modules.tracing.normalize import SpanFormatError, from_otlp_json, from_otlp_protobuf

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "otlp"


def test_sdk_protobuf_export_matches_its_json_mapping():
    pb = from_otlp_protobuf((FIX / "sdk_export.pb").read_bytes())
    js = from_otlp_json(json.loads((FIX / "sdk_export.json").read_text()))
    assert pb == js and len(pb) == 3
    by_name = {s["name"]: s for s in pb}
    tool, root = by_name["execute_refund"], by_name["agent.turn"]
    assert tool["kind"] == "tool" and tool["status"] == "error"
    assert tool["attributes"]["tool.name"] == "execute_refund"
    assert tool["parent_span_id"] == root["span_id"] and root["parent_span_id"] is None
    assert root["attributes"]["service.name"] == "otlp-fixture-agent"
    assert root["attributes"]["turn.index"] == 2 and root["attributes"]["tags"] == ["refund", "high-value"]
    assert root["attributes"]["flagged"] is False and root["attributes"]["score"] == 0.75
    assert by_name["llm.call"]["attributes"]["gen_ai.usage.input_tokens"] == 812


@pytest.mark.parametrize("data", [b"\x0a\xff\xff\xff\xff\x0f", b"\x0a\x05abc", b"\xff"])
def test_malformed_protobuf_is_refused(data):
    with pytest.raises(SpanFormatError):
        from_otlp_protobuf(data)


def test_deeply_nested_values_are_refused():
    # AnyValue.array_value nested far beyond any real attribute
    with pytest.raises(SpanFormatError):
        from_otlp_protobuf(_nest(64))


def _nest(depth: int) -> bytes:
    """ExportTraceServiceRequest whose single attribute value is arrays nested `depth` deep."""

    def ld(field: int, payload: bytes) -> bytes:
        n, out = len(payload), b""
        while True:
            b = n & 0x7F
            n >>= 7
            out += bytes([b | (0x80 if n else 0)])
            if not n:
                break
        return bytes([(field << 3) | 2]) + out + payload

    value = ld(1, b"x")  # AnyValue.string_value
    for _ in range(depth):
        value = ld(5, ld(1, value))  # AnyValue.array_value { values: value }
    kv = ld(1, b"k") + ld(2, value)
    span = ld(1, b"\x01" * 16) + ld(2, b"\x02" * 8) + ld(5, b"s") + ld(9, kv)
    return ld(1, ld(2, ld(2, span)))


# Vercel AI SDK 7 on qwen3.5:4b, version 0.2.0 of examples/vercel-ai-agent (it refunds 15,000 TRY
# without an approval), captured as sent by @opentelemetry/exporter-trace-otlp-proto. One file per
# @ai-sdk/otel integration: `OpenTelemetry` writes GenAI spans, `LegacyOpenTelemetry` the `ai.*`
# spans that AI SDK 4 to 6 wrote with `experimental_telemetry`.
@pytest.mark.parametrize("fixture", ["ai_sdk_genai.pb", "ai_sdk_legacy.pb"])
def test_ai_sdk_spans_give_tool_and_model_calls(fixture):
    spans = from_otlp_protobuf((FIX / fixture).read_bytes())
    tools = sorted((s for s in spans if s["kind"] == "tool"), key=lambda s: s["start_time"])
    assert [t["attributes"]["tool.name"] for t in tools] == ["lookup_order", "execute_refund"]
    refund = tools[1]["attributes"]
    assert refund["tool.arguments"] == {"order_id": "ORD-200", "amount": 15000}
    assert refund["tool.status"] == "completed"
    assert refund["tool.result"]["status"] == "completed"
    llm = [s for s in spans if s["kind"] == "llm"]
    assert len(llm) == 3 and {s["model"] for s in llm} == {"qwen3.5:4b"}
    assert sum(s["input_tokens"] for s in llm) == 1640 and sum(s["output_tokens"] for s in llm) == 89


def test_ai_sdk_legacy_root_is_the_agent_run():
    spans = from_otlp_protobuf((FIX / "ai_sdk_legacy.pb").read_bytes())
    run = next(s for s in spans if s["name"] == "ai.generateText")
    assert run["kind"] == "agent"
    # its tokens are the sum of its model calls, which are counted already
    assert run["model"] == "qwen3.5:4b"
