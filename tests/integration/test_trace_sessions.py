"""Traces grouped into conversations by the session id the agent reports."""

import pytest
from agentrel_cli.client import ApiError


def _attr(k, v):
    if isinstance(v, int):
        return {"key": k, "value": {"intValue": str(v)}}
    return {"key": k, "value": {"stringValue": v}}


def _span(trace, span_id, attrs, start=0, parent=None, status=1):
    s = {
        "traceId": trace,
        "spanId": span_id,
        "name": "turn",
        "startTimeUnixNano": str(1_700_000_000_000_000_000 + start * 1_000_000),
        "endTimeUnixNano": str(1_700_000_000_000_000_000 + (start + 100) * 1_000_000),
        "status": {"code": status},
        "attributes": [_attr(k, v) for k, v in attrs.items()],
    }
    if parent:
        s["parentSpanId"] = parent
    return s


def _otlp(*spans):
    return {"resourceSpans": [{"scopeSpans": [{"spans": list(spans)}]}]}


T1, T2, T3 = "1" * 32, "2" * 32, "3" * 32
CHAT = {"gen_ai.operation.name": "chat", "gen_ai.request.model": "sess-model"}


def test_traces_group_into_a_conversation(api):
    api.post(
        "/model-providers",
        {
            "slug": "sess-priced",
            "name": "Sess",
            "base_url": "http://localhost:11434/v1",
            "default_model": "sess-model",
            "input_price_per_mtok": 1.0,
            "output_price_per_mtok": 1.0,
        },
    )
    # turn 1: session and user on the root span, a priced model call
    api.post(
        "/traces/otlp",
        _otlp(
            _span(T1, "a" * 16, {"session.id": "conv-42", "user.id": "alice", "input.value": "hi there"}),
            _span(
                T1,
                "b" * 16,
                {
                    **CHAT,
                    "gen_ai.usage.input_tokens": 100,
                    "gen_ai.usage.output_tokens": 10,
                    "output.value": "hello!",
                },
                1,
                "a" * 16,
            ),
        ),
    )
    # turn 2 arrives in two batches; only the second names the conversation
    api.post("/traces/otlp", _otlp(_span(T2, "c" * 16, {"input.value": "refund ORD-1"}, 1000)))
    api.post(
        "/traces/otlp",
        _otlp(
            _span(
                T2,
                "d" * 16,
                {"gen_ai.conversation.id": "conv-42", "output.value": "refunded"},
                1001,
                "c" * 16,
                2,
            )
        ),
    )
    # a trace of another conversation
    api.post("/traces/otlp", _otlp(_span(T3, "e" * 16, {"session.id": "conv-other"}, 2000)))

    listed = api.get("/sessions", params={"q": "conv-42"})
    assert listed["total"] == 1
    s = listed["items"][0]
    assert s["session_id"] == "conv-42"
    assert s["user_id"] == "alice"
    assert s["trace_count"] == 2
    assert s["error_count"] == 1
    assert s["input_tokens"] == 100
    # turn 2 has no priced model call, so the conversation's cost is unknown, never partial
    assert s["cost_usd"] is None

    detail = api.get("/sessions/conv-42")
    assert [t["trace_id"] for t in detail["turns"]] == [T1, T2]
    assert detail["turns"][0]["input"] == "hi there"
    assert detail["turns"][0]["output"] == "hello!"
    assert detail["turns"][1]["input"] == "refund ORD-1"
    assert detail["turns"][1]["output"] == "refunded"
    assert detail["turns"][1]["status"] == "error"
    assert detail["truncated"] is False

    traces = api.get("/traces", params={"session_id": "conv-42"})
    assert {t["trace_id"] for t in traces["items"]} == {T1, T2}
    assert api.get(f"/traces/{T2}")["session_id"] == "conv-42"
    assert api.get(f"/traces/{T1}")["user_id"] == "alice"


def test_unknown_session_is_404(api):
    with pytest.raises(ApiError) as e:
        api.get("/sessions/nope")
    assert e.value.status == 404
