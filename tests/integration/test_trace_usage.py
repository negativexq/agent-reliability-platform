"""OTLP traces from GenAI-instrumented agents: kinds, tool calls, tokens and cost end to end."""


def _attr(k, v):
    if isinstance(v, int):
        return {"key": k, "value": {"intValue": str(v)}}
    return {"key": k, "value": {"stringValue": v}}


def _span(span_id, name, attrs, parent=None, start=0, status=1):
    s = {
        "traceId": "e" * 32,
        "spanId": span_id,
        "name": name,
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


AGENT = "a" * 16
LLM1, LLM2, TOOL = "b" * 16, "c" * 16, "d" * 16


def test_genai_trace_is_read_and_priced(api):
    api.post(
        "/model-providers",
        {
            "slug": "priced",
            "name": "Priced",
            "base_url": "http://localhost:11434/v1",
            "default_model": "gpt-test",
            "input_price_per_mtok": 2.0,
            "output_price_per_mtok": 10.0,
        },
    )
    chat = {"gen_ai.operation.name": "chat", "gen_ai.request.model": "gpt-test"}
    api.post(
        "/traces/otlp",
        _otlp(
            _span(
                AGENT,
                "invoke_agent support",
                {"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": "support"},
            ),
            _span(
                LLM1,
                "chat gpt-test",
                {**chat, "gen_ai.usage.input_tokens": 1000, "gen_ai.usage.output_tokens": 200},
                AGENT,
                1,
            ),
        ),
    )
    # a second batch of the same trace: the roll-up covers every span, not only the last batch
    api.post(
        "/traces/otlp",
        _otlp(
            _span(
                TOOL,
                "execute_tool execute_refund",
                {
                    "gen_ai.operation.name": "execute_tool",
                    "gen_ai.tool.name": "execute_refund",
                    "gen_ai.tool.call.arguments": '{"order_id": "ORD-100"}',
                },
                AGENT,
                2,
                status=2,
            ),
            _span(
                LLM2,
                "chat gpt-test",
                {**chat, "gen_ai.usage.input_tokens": 500, "gen_ai.usage.output_tokens": 100},
                AGENT,
                3,
            ),
        ),
    )
    t = api.get(f"/traces/{'e' * 32}")
    by_id = {s["span_id"]: s for s in t["spans"]}
    assert by_id[AGENT]["kind"] == "agent" and by_id[LLM1]["kind"] == "llm"
    tool = by_id[TOOL]
    assert tool["kind"] == "tool"
    assert tool["attributes"]["tool.name"] == "execute_refund"
    assert tool["attributes"]["tool.arguments"] == {"order_id": "ORD-100"}
    assert tool["attributes"]["tool.status"] == "failed"
    assert by_id[LLM1]["cost_usd"] == (1000 * 2.0 + 200 * 10.0) / 1_000_000
    assert (t["input_tokens"], t["output_tokens"], t["models"]) == (1500, 300, ["gpt-test"])
    assert abs(t["cost_usd"] - (1500 * 2.0 + 300 * 10.0) / 1_000_000) < 1e-12

    listed = next(x for x in api.get("/traces")["items"] if x["trace_id"] == "e" * 32)
    assert listed["input_tokens"] == 1500 and listed["cost_usd"] == t["cost_usd"]


def test_unpriced_model_leaves_cost_unknown(api):
    api.post(
        "/traces/otlp",
        _otlp(
            _span(
                LLM1,
                "chat other",
                {
                    "gen_ai.operation.name": "chat",
                    "gen_ai.request.model": "no-price-model",
                    "gen_ai.usage.input_tokens": 10,
                    "gen_ai.usage.output_tokens": 2,
                },
            )
        ),
    )
    t = api.get(f"/traces/{'e' * 32}")
    assert t["input_tokens"] == 10 and t["cost_usd"] is None
