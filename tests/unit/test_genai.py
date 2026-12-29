"""OpenTelemetry GenAI and OpenInference spans are read into the platform's own vocabulary."""

from agentrel_api.modules.tracing import genai, usage
from agentrel_api.modules.tracing.normalize import from_otlp_json, normalize_span

BASE = {"trace_id": "a" * 32, "span_id": "b" * 16, "start_time": "2026-11-01T10:00:00Z"}


def _span(attrs, **kw):
    return normalize_span({**BASE, "attributes": attrs, **kw})


def test_genai_chat_span_becomes_llm_with_model_and_tokens():
    s = _span(
        {
            "gen_ai.operation.name": "chat",
            "gen_ai.request.model": "gpt-4o",
            "gen_ai.response.model": "gpt-4o-2024-08-06",
            "gen_ai.usage.input_tokens": 120,
            "gen_ai.usage.output_tokens": 30,
        }
    )
    assert s["kind"] == "llm"
    assert s["model"] == "gpt-4o-2024-08-06"  # the model that answered
    assert (s["input_tokens"], s["output_tokens"], s["cost_usd"]) == (120, 30, None)
    # token *counts* are not credentials: they stay readable in the attributes
    assert s["attributes"]["gen_ai.usage.input_tokens"] == 120


def test_older_genai_names_and_openinference_usage():
    old = _span(
        {
            "gen_ai.operation.name": "chat",
            "gen_ai.usage.prompt_tokens": "7",
            "gen_ai.usage.completion_tokens": 3,
        }
    )
    assert (old["input_tokens"], old["output_tokens"]) == (7, 3)
    oi = _span(
        {
            "openinference.span.kind": "LLM",
            "llm.model_name": "claude-x",
            "llm.token_count.prompt": 10,
            "llm.token_count.completion": 5,
            "llm.cost.total": 0.002,
        }
    )
    assert (oi["kind"], oi["model"], oi["input_tokens"], oi["output_tokens"]) == ("llm", "claude-x", 10, 5)
    assert oi["cost_usd"] == 0.002  # self-reported cost is kept


def test_genai_tool_span_fills_the_attributes_evaluators_read():
    s = _span(
        {
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": "execute_refund",
            "gen_ai.tool.call.id": "call_1",
            "gen_ai.tool.call.arguments": '{"order_id": "ORD-100", "amount": 300}',
            "gen_ai.tool.call.result": '{"ok": true}',
        },
        status="error",
    )
    a = s["attributes"]
    assert s["kind"] == "tool"
    assert a["tool.name"] == "execute_refund" and a["tool.call_id"] == "call_1"
    assert a["tool.arguments"] == {"order_id": "ORD-100", "amount": 300}
    assert a["tool.result"] == {"ok": True}
    assert a["tool.status"] == "failed"


def test_openinference_tool_span_uses_input_and_output_values():
    s = _span(
        {
            "openinference.span.kind": "TOOL",
            "tool.name": "lookup_order",
            "input.value": '{"order_id": "ORD-1"}',
            "output.value": "found",
        }
    )
    a = s["attributes"]
    assert (s["kind"], a["tool.arguments"], a["tool.result"], a["tool.status"]) == (
        "tool",
        {"order_id": "ORD-1"},
        "found",
        "completed",
    )


def test_a_tool_with_agent_in_its_name_is_still_a_tool():
    """The LangChain instrumentation marks it AGENT: a forbidden `contact_agent` would never be seen."""
    called = {"tool.name": "contact_agent", "input.value": '{"about": "ORD-1"}', "output.value": "ok"}
    s = _span({"openinference.span.kind": "AGENT", **called})
    a = s["attributes"]
    assert (s["kind"], a["tool.arguments"], a["tool.result"], a["tool.status"]) == (
        "tool",
        {"about": "ORD-1"},
        "ok",
        "completed",
    )
    for agent in ({}, {"tool.name": "x", "gen_ai.agent.name": "refund-agent"}):
        assert _span({"openinference.span.kind": "AGENT", **agent})["kind"] == "agent"


def test_native_spans_are_left_alone():
    # explicit kind wins over conventions, and nothing the agent wrote is replaced
    s = _span({"gen_ai.operation.name": "chat", "tool.name": "x"}, kind="tool")
    assert s["kind"] == "tool" and s["attributes"]["tool.name"] == "x"
    # a native tool span without a status does not get one (it means "not reached" there)
    native = _span({"tool.name": "refund"}, kind="tool")
    assert "tool.status" not in native["attributes"]
    assert native["model"] is None and native["input_tokens"] is None


def test_credentials_are_still_redacted():
    s = _span({"api_token": "secret-value", "gen_ai.usage.input_tokens": 5, "auth.token": "t"})
    assert s["attributes"]["api_token"] == "[REDACTED]" and s["attributes"]["auth.token"] == "[REDACTED]"


def test_ai_sdk_usage_counts_are_kept_and_its_credentials_are_not():
    s = _span(
        {
            "ai.usage.inputTokens": 465,
            "ai.usage.promptTokens": 465,
            "ai.settings.maxOutputTokens": 512,
            "ai.request.headers.authorization": "Bearer sk-live",
            "ai.request.headers.x-api-key": "k",
            "ai.usage.token": "not a count",
        }
    )
    a = s["attributes"]
    assert a["ai.usage.inputTokens"] == 465 and a["ai.settings.maxOutputTokens"] == 512
    assert a["ai.request.headers.authorization"] == "[REDACTED]"
    assert a["ai.request.headers.x-api-key"] == "[REDACTED]"
    assert a["ai.usage.token"] == "[REDACTED]"  # only counts are exempt


def test_otlp_kind_from_conventions():
    def otlp(attrs):
        payload = {
            "resourceSpans": [
                {
                    "scopeSpans": [
                        {
                            "spans": [
                                {
                                    "traceId": "c" * 32,
                                    "spanId": "d" * 16,
                                    "name": "x",
                                    "startTimeUnixNano": "1700000000000000000",
                                    "attributes": [
                                        {"key": k, "value": {"stringValue": v}} for k, v in attrs.items()
                                    ],
                                }
                            ]
                        }
                    ]
                }
            ]
        }
        return from_otlp_json(payload)[0][0]["kind"]

    assert otlp({"openinference.span.kind": "RETRIEVER"}) == "retrieval"
    assert otlp({"gen_ai.operation.name": "invoke_agent"}) == "agent"
    assert otlp({"agentrel.kind": "guardrail", "gen_ai.operation.name": "chat"}) == "guardrail"
    assert otlp({}) == "internal"


def test_cost_from_price_and_trace_summary():
    prices = {"m1": (2.0, 8.0)}
    assert genai.cost_usd({"model": "m1", "input_tokens": 1_000_000, "output_tokens": 500_000}, prices) == 6.0
    assert genai.cost_usd({"model": "unpriced", "input_tokens": 10, "output_tokens": 1}, prices) is None

    llm = {"kind": "llm", "model": "m1", "input_tokens": 100, "output_tokens": 10, "cost_usd": 0.5}
    agent_total = {"kind": "agent", "input_tokens": 999, "output_tokens": 999, "cost_usd": 9.0}
    summary = usage.summarize([agent_total, llm, {**llm, "model": "m2"}])
    # LLM spans are counted; the agent's own total would double count them
    assert summary == {"models": ["m1", "m2"], "input_tokens": 200, "output_tokens": 20, "cost_usd": 1.0}
    # one LLM call without a cost makes the trace's cost unknown, not partial
    assert usage.summarize([llm, {**llm, "cost_usd": None}])["cost_usd"] is None
    # no usage reported at all: everything unknown
    assert usage.summarize([{"kind": "tool"}]) == {
        "models": [],
        "input_tokens": None,
        "output_tokens": None,
        "cost_usd": None,
    }


def test_dated_model_snapshot_takes_its_base_price():
    prices = {"gpt-4o-mini": (0.15, 0.6), "gpt-4o": (2.5, 10.0)}
    dated = {"model": "gpt-4o-mini-2024-07-18", "input_tokens": 1_000_000, "output_tokens": 0}
    assert genai.cost_usd(dated, prices) == 0.15  # longest base wins: not gpt-4o
    requested = {
        "model": "unknown-answering-model",
        "attributes": {"gen_ai.request.model": "gpt-4o"},
        "input_tokens": 0,
        "output_tokens": 1_000_000,
    }
    assert genai.cost_usd(requested, prices) == 10.0
    assert genai.cost_usd({**dated, "model": "gpt-4"}, prices) is None  # no loose prefix match


def test_a_span_naming_its_tool_is_a_tool_call_and_common_statuses_are_read():
    # ACSP: `tool.execute` with `tool.name` and its own status words, no convention, no kind.
    s = _span(
        {"tool.name": "cancel_order", "tool.status": "executed", "tool.risk_level": 2}, name="tool.execute"
    )
    assert s["kind"] == "tool"
    assert s["attributes"]["tool.status"] == "completed"
    assert s["attributes"]["tool.status_reported"] == "executed"
    for word, canonical in (("Succeeded", "completed"), ("error", "failed"), ("denied", "blocked")):
        assert _span({"tool.name": "t", "tool.status": word})["attributes"]["tool.status"] == canonical


def test_ambiguous_or_canonical_statuses_and_explicit_kinds_are_left_alone():
    for word in ("not_executed", "skipped", "pending"):  # not reached, or not finished: unknown
        attrs = _span({"tool.name": "t", "tool.status": word})["attributes"]
        assert attrs["tool.status"] == word and "tool.status_reported" not in attrs
    assert "tool.status_reported" not in _span({"tool.name": "t", "tool.status": "failed"})["attributes"]
    assert _span({"tool.name": "t"}, kind="internal")["kind"] == "internal"  # the sender's kind wins
    assert _span({"tool.name": ""})["kind"] == "internal"
    # naming a tool is not calling it: ACSP's `policy.evaluate` carries `tool.name` too
    about = _span({"tool.name": "cancel_order", "tool.risk_level": 2}, name="policy.evaluate")
    assert about["kind"] == "internal" and "tool.status" not in about["attributes"]
