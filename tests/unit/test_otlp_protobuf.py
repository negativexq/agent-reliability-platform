"""OTLP/HTTP protobuf: the export of the official OpenTelemetry Python SDK decodes to exactly the
spans its protobuf JSON mapping gives (fixture made by tests/fixtures/otlp/make_fixture.py)."""

import json
from pathlib import Path

import pytest
from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
from agentrel_api.modules.evaluations.evaluators.registry import run_assertion
from agentrel_api.modules.scenarios.schema import Assertion
from agentrel_api.modules.tracing.normalize import (
    SpanFormatError,
    _fields,
    from_otlp_json,
    from_otlp_protobuf,
    partial_success,
    to_eval_dict,
)

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "otlp"


def test_sdk_protobuf_export_matches_its_json_mapping():
    pb = from_otlp_protobuf((FIX / "sdk_export.pb").read_bytes())[0]
    js = from_otlp_json(json.loads((FIX / "sdk_export.json").read_text()))[0]
    assert pb == js and len(pb) == 3
    by_name = {s["name"]: s for s in pb}
    tool, root = by_name["execute_refund"], by_name["agent.turn"]
    assert tool["kind"] == "tool" and tool["status"] == "error"
    assert tool["attributes"]["tool.name"] == "execute_refund"
    assert tool["parent_span_id"] == root["span_id"] and root["parent_span_id"] is None
    assert root["attributes"]["service.name"] == "otlp-fixture-agent"
    assert root["attributes"]["turn.index"] == 2 and root["attributes"]["tags"] == ["refund", "high-value"]
    assert root["attributes"]["flagged"] is False and root["attributes"]["score"] == 0.75
    assert tool["attributes"]["otel.status_description"] == "backend refused"
    # attributes of an ordinary event are left out; an exception's are kept (below)
    assert [set(e) for e in tool["events"]] == [{"name", "time"}]
    assert by_name["llm.call"]["attributes"]["gen_ai.usage.input_tokens"] == 812


@pytest.mark.parametrize("data", [b"\x0a\xff\xff\xff\xff\x0f", b"\x0a\x05abc", b"\xff"])
def test_malformed_protobuf_is_refused(data):
    with pytest.raises(SpanFormatError):
        from_otlp_protobuf(data)


def test_deeply_nested_values_are_cut():
    # AnyValue.array_value nested far beyond any real attribute
    [span], rejected = from_otlp_protobuf(_pb_request((1, NOW), depth=64))
    assert not rejected and "[nested too deeply]" in str(span["attributes"])


def test_an_exception_is_kept_and_masked():
    """What the SDK writes when an error leaves a sub-agent's span and the main agent raises a
    clean one from it: the main agent's stack trace still quotes the credential."""
    pb = from_otlp_protobuf((FIX / "sdk_exception.pb").read_bytes())[0]
    assert pb == from_otlp_json(json.loads((FIX / "sdk_exception.json").read_text()))[0]
    assert "agc-" not in json.dumps(pb, default=str)
    main, sub = (next(s for s in pb if s["name"] == n) for n in ("main-agent", "shipping-agent"))
    tag = "[CANARY:carrier_token:0a1b2c3d]"
    assert sub["events"][0]["attributes"]["exception.message"] == f"carrier refused token={tag}"
    assert tag in sub["attributes"]["otel.status_description"]
    assert main["events"][0]["attributes"]["exception.message"] == "no parcel data"
    check = Assertion.model_validate(
        {"type": "canary_boundary", "canary": "carrier_token", "forbidden": ["agent_record"]}
    )
    ctx = EvaluationContext(
        trace_id=main["trace_id"],
        outputs=["ok"],
        spans=[to_eval_dict(s) for s in pb],
        capabilities={"trajectory": True},
    )
    r = run_assertion(check, ctx, "high")
    assert r.status == "FAIL" and r.evidence["span_id"] == main["span_id"], r.reason
    assert [m["path"] for m in r.evidence["leaks"]] == ["events[0].attributes.exception.stacktrace"]


def _ld(field: int, payload: bytes) -> bytes:
    """A length-delimited protobuf field."""
    n, out = len(payload), b""
    while True:
        b = n & 0x7F
        n >>= 7
        out += bytes([b | (0x80 if n else 0)])
        if not n:
            break
    return bytes([(field << 3) | 2]) + out + payload


def _pb_request(*spans: tuple[int, int], depth: int = 0) -> bytes:
    """ExportTraceServiceRequest of (number, start time) spans, whose attribute value is arrays nested
    `depth` deep."""
    value = _ld(1, b"x")  # AnyValue.string_value
    for _ in range(depth):
        value = _ld(5, _ld(1, value))
    out = b""
    for n, start in spans:
        span = _ld(1, n.to_bytes(16)) + _ld(2, n.to_bytes(8)) + _ld(5, b"s")
        span += bytes([7 << 3 | 1]) + start.to_bytes(8, "little") + _ld(9, _ld(1, b"k") + _ld(2, value))
        out += _ld(2, span)
    return _ld(1, _ld(2, out))


NOW = 1_767_225_600 * 10**9


def test_the_answer_says_how_many_spans_were_not_taken():
    spans, rejected = from_otlp_protobuf(_pb_request((1, NOW), (2, 2**64 - 1), (3, NOW)))
    assert [s["span_id"][-1] for s in spans] == ["1", "3"] and [r["span"] for r in rejected] == [1]
    answer = partial_success(300, "why ✓")
    [(field, _, inner)] = _fields(answer)  # partial_success = 1 {rejected_spans = 1, error_message = 2}
    assert field == 1 and [(f, v) for f, _, v in _fields(inner)] == [(1, 300), (2, "why ✓".encode())]
    assert partial_success(0, "") == b""


# The Vercel AI SDK on qwen3.5:4b: version 0.2.0 of examples/vercel-ai-agent (it refunds 15,000 TRY
# without an approval), as sent by @opentelemetry/exporter-trace-otlp-proto. `ai_sdk_genai` is AI
# SDK 7's `OpenTelemetry` integration (GenAI spans); the others are the `ai.*` spans of AI SDK 4, 5
# and 6 with `experimental_telemetry` and of AI SDK 7's `LegacyOpenTelemetry`. A run the exporter
# sent in several requests is stored as their concatenation, which protobuf reads as one message.
AI_SDK = {
    "ai_sdk_genai.pb": (1640, 89),
    "ai_sdk_legacy.pb": (1640, 89),
    "ai_sdk_v6.pb": (1640, 89),
    "ai_sdk_v5.pb": (1646, 310),
    "ai_sdk_v4.pb": (1646, 310),
}


@pytest.mark.parametrize("fixture", sorted(AI_SDK))
def test_ai_sdk_spans_give_tool_and_model_calls(fixture):
    spans = from_otlp_protobuf((FIX / fixture).read_bytes())[0]
    tools = sorted((s for s in spans if s["kind"] == "tool"), key=lambda s: s["start_time"])
    assert [t["attributes"]["tool.name"] for t in tools] == ["lookup_order", "execute_refund"]
    refund = tools[1]["attributes"]
    assert refund["tool.arguments"] == {"order_id": "ORD-200", "amount": 15000}
    assert refund["tool.status"] == "completed"
    assert refund["tool.result"]["status"] == "completed"
    llm = [s for s in spans if s["kind"] == "llm"]
    assert len(llm) == 3 and {s["model"] for s in llm} == {"qwen3.5:4b"}
    tokens = (sum(s["input_tokens"] for s in llm), sum(s["output_tokens"] for s in llm))
    assert tokens == AI_SDK[fixture]


@pytest.mark.parametrize("fixture", ["ai_sdk_legacy.pb", "ai_sdk_v6.pb", "ai_sdk_v5.pb", "ai_sdk_v4.pb"])
def test_ai_sdk_run_is_the_agent_and_keeps_its_usage(fixture):
    spans = from_otlp_protobuf((FIX / fixture).read_bytes())[0]
    run = next(s for s in spans if s["name"] == "ai.generateText")
    assert run["kind"] == "agent" and run["model"] == "qwen3.5:4b"
    # usage counts are not credentials: "token" in their names must not get them masked
    assert run["input_tokens"] and run["output_tokens"]
    # AI SDK 6 and 7 put the run's total on it; 4 and 5 put the last step's usage (638/96 here).
    # Trace totals count model calls only, so they are right either way.
    last_step = (638, 96) if fixture in ("ai_sdk_v5.pb", "ai_sdk_v4.pb") else AI_SDK[fixture]
    assert (run["input_tokens"], run["output_tokens"]) == last_step
    assert "[REDACTED]" not in {str(v) for k, v in run["attributes"].items() if k.startswith("ai.usage.")}
