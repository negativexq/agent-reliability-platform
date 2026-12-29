"""Read spans written to the OpenTelemetry GenAI conventions and to OpenInference.

Agents built on common frameworks describe LLM calls, tool calls and agent steps with one of
two vocabularies:

- OpenTelemetry GenAI semantic conventions (`gen_ai.*`; https://opentelemetry.io/docs/specs/semconv/gen-ai/),
  still marked Development, so older attribute names are accepted too;
- OpenInference (`openinference.span.kind`, `llm.*`, `tool.*`, `input.value`; used by Phoenix
  and its instrumentations);
- the Vercel AI SDK's own `ai.*` spans (`ai.generateText`, `ai.generateText.doGenerate`,
  `ai.toolCall`), written by AI SDK 4 to 6 with `experimental_telemetry` and by AI SDK 7's
  `LegacyOpenTelemetry` (checked against real output of 4.3, 5.0, 6.0 and 7.0). AI SDK 7's
  `OpenTelemetry` writes GenAI spans.

This module maps both onto what the platform's evaluators and views read: the span kind,
`tool.name` / `tool.arguments` / `tool.result` / `tool.status` for tool calls, and the model
and token counts for LLM calls. It only fills keys that are missing: whatever the agent wrote
itself, and every native span, is kept as is.
"""

import json
import math
from typing import Any

# OpenInference span kinds (upper case on the wire).
_OPENINFERENCE_KINDS = {
    "LLM": "llm",
    "EMBEDDING": "llm",
    "TOOL": "tool",
    "AGENT": "agent",
    "RETRIEVER": "retrieval",
    "RERANKER": "retrieval",
    "GUARDRAIL": "guardrail",
    "CHAIN": "internal",
    "EVALUATOR": "internal",
    "PROMPT": "internal",
}
# `gen_ai.operation.name` values.
_GENAI_OPERATIONS = {
    "chat": "llm",
    "text_completion": "llm",
    "generate_content": "llm",
    "embeddings": "llm",
    "realtime_inference": "llm",
    "execute_tool": "tool",
    "invoke_agent": "agent",
    "create_agent": "agent",
}
# Operations on what an agent keeps between conversations, and which way the content goes: a search
# brings it in, a write leaves it there for later ones.
MEMORY_OPERATIONS = {
    "search_memory": "read",
    "create_memory": "write",
    "update_memory": "write",
    "upsert_memory": "write",
    "delete_memory": "manage",
    "create_memory_store": "manage",
    "delete_memory_store": "manage",
}
# Steps that are neither a model call, a tool call nor an agent.
_GENAI_STEPS = {
    "retrieval": "retrieval",
    "plan": "plan",
    # the application decides what comes next, not a model (LangGraph's StateGraph, a CrewAI crew)
    "invoke_workflow": "workflow",
    **dict.fromkeys(MEMORY_OPERATIONS, "memory"),
}
# Which way the content went, whatever the operation was called: a library whose `put` does not know whether
# there was a record before says `upsert_memory` for every one it keeps.
_MEMORY_WAYS = {"memory_read": "read", "memory_write": "write"}
# What a check can ask for as `step:<name>`: one operation, every step of a kind, or one way of the memory.
STEP_NAMES = tuple(sorted({*_GENAI_STEPS, *_GENAI_STEPS.values(), *_MEMORY_WAYS}))

# Vercel AI SDK `ai.operationId` values: the generation call is the agent run (it loops over
# model and tool calls), `do*` are the provider calls, `ai.toolCall` a tool execution.
_AI_SDK_RUNS = {"ai.generateText", "ai.streamText", "ai.generateObject", "ai.streamObject"}
_AI_SDK_MODEL_CALLS = (".doGenerate", ".doStream", ".doEmbed")

# First key present wins.
_MODEL_KEYS = (
    "gen_ai.response.model",
    "gen_ai.request.model",
    "llm.model_name",
    "ai.response.model",
    "ai.model.id",
)
# The same, told apart: the name the agent asked for, and the one that did the work. OpenInference has one
# name for both, of the model that was used.
_ASKED_KEYS = ("gen_ai.request.model", "ai.model.id")
_ANSWERED_KEYS = ("gen_ai.response.model", "ai.response.model", "llm.model_name")
_INPUT_TOKEN_KEYS = (
    "gen_ai.usage.input_tokens",
    "gen_ai.usage.prompt_tokens",
    "llm.token_count.prompt",
    "ai.usage.inputTokens",  # AI SDK 6, 7
    "ai.usage.promptTokens",  # AI SDK 4, 5
)
_OUTPUT_TOKEN_KEYS = (
    "gen_ai.usage.output_tokens",
    "gen_ai.usage.completion_tokens",
    "llm.token_count.completion",
    "ai.usage.outputTokens",
    "ai.usage.completionTokens",
)
# A cost the agent or its framework reported itself, in USD.
_COST_KEYS = ("agentrel.cost_usd", "gen_ai.usage.cost", "llm.cost.total")


def _first(attrs: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for k in keys:
        v = attrs.get(k)
        if v is not None and v != "":
            return v
    return None


def _count(v: Any) -> int | None:
    try:
        n = int(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if 0 <= n < 2**31 else None  # beyond that it counts no tokens, and has no column


def _amount(v: Any) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return x if math.isfinite(x) and x >= 0 else None


def _json_or_text(v: Any) -> Any:
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


def _openinference_kind(attrs: dict[str, Any]) -> str | None:
    """The LangChain instrumentation writes AGENT for whatever has "agent" in its name, a tool like
    `contact_agent` too. It gives only tools a `tool.name`, and that call must not go unseen."""
    kind = str(attrs.get("openinference.span.kind", "")).upper()
    if kind == "AGENT" and attrs.get("tool.name") and not attrs.get("gen_ai.agent.name"):
        kind = "TOOL"
    return _OPENINFERENCE_KINDS.get(kind)


def _step_kind(op: str) -> str | None:
    # `invoke_<entry point>` is what the conventions tell a framework to call its own way in
    return _GENAI_STEPS.get(op) or ("workflow" if op.startswith("invoke_") else None)


def operation(attrs: dict[str, Any]) -> str:
    return str(attrs.get("gen_ai.operation.name") or "").lower()


def memory_access(span: dict[str, Any]) -> str | None:
    """Whether a step reads the agent's memory, writes it or only manages it; None when it does not say."""
    return MEMORY_OPERATIONS.get(operation(span.get("attributes") or {}))


def is_memory(span: dict[str, Any]) -> bool:
    return span.get("kind") == "memory" or memory_access(span) is not None


def step_kind(name: str) -> str:
    """The kind behind one of `STEP_NAMES`."""
    return "memory" if name in _MEMORY_WAYS else _GENAI_STEPS.get(name, name)


def is_step(span: dict[str, Any], name: str) -> bool:
    """`name`: one of `STEP_NAMES`."""
    if way := _MEMORY_WAYS.get(name):
        return memory_access(span) == way
    return span.get("kind") == name or operation(span.get("attributes") or {}) == name


def convention_kind(attrs: dict[str, Any]) -> str | None:
    """The platform span kind implied by OpenInference or GenAI attributes, if any."""
    op = operation(attrs)
    if oi := _openinference_kind(attrs):
        # CHAIN says only that it is some step; the operation may say which
        return _step_kind(op) or oi if oi == "internal" else oi
    if op in _GENAI_OPERATIONS:
        return _GENAI_OPERATIONS[op]
    ai_op = attrs.get("ai.operationId")
    if isinstance(ai_op, str):
        if ai_op == "ai.toolCall":
            return "tool"
        if ai_op.endswith(_AI_SDK_MODEL_CALLS):
            return "llm"
        if ai_op in _AI_SDK_RUNS:
            return "agent"
    if isinstance(attrs.get("tool.name"), str) and attrs["tool.name"] and "tool.status" in attrs:
        # No convention, but the span reports the outcome of calling a tool (`tool.execute` with
        # `tool.name: cancel_order`, `tool.status: executed`): that is a tool call. A span that
        # only names a tool (a policy check about it) is not.
        return "tool"
    return _step_kind(op)


TOOL_STATUSES = frozenset({"attempted", "blocked", "completed", "failed"})
# Values agents commonly write for the same outcomes. Only unambiguous ones: a value that could
# mean "not reached" or "still pending" (`not_executed`, `skipped`, `pending`) is left as it is.
_TOOL_STATUS_ALIASES = {
    "executed": "completed",
    "succeeded": "completed",
    "success": "completed",
    "successful": "completed",
    "ok": "completed",
    "done": "completed",
    "error": "failed",
    "errored": "failed",
    "failure": "failed",
    "denied": "blocked",
    "rejected": "blocked",
    "refused": "blocked",
}


def enrich(kind: str, status: str, attrs: dict[str, Any]) -> dict[str, Any]:
    """Fill the platform's tool attributes from GenAI or OpenInference ones. Returns a copy;
    keys already present are never replaced."""
    out = dict(attrs)
    if kind != "tool":
        return out
    oi_tool = _openinference_kind(attrs) == "tool"
    sources: dict[str, Any] = {
        "tool.name": _first(attrs, ("gen_ai.tool.name", "ai.toolCall.name")),
        "tool.call_id": _first(attrs, ("gen_ai.tool.call.id", "ai.toolCall.id")),
        "tool.arguments": _json_or_text(
            _first(attrs, ("gen_ai.tool.call.arguments", "ai.toolCall.args"))
            if not oi_tool or "gen_ai.tool.call.arguments" in attrs
            else attrs.get("input.value")
        ),
        "tool.result": _json_or_text(
            _first(attrs, ("gen_ai.tool.call.result", "ai.toolCall.result"))
            if not oi_tool or "gen_ai.tool.call.result" in attrs
            else attrs.get("output.value")
        ),
    }
    from_convention = False
    for key, value in sources.items():
        if value is not None and key not in out:
            out[key] = value
            from_convention = True
    # Only spans written to a convention get a derived status: a native tool span without one
    # means something else to the evaluators (not reached, still pending).
    written_to_convention = oi_tool or "gen_ai.operation.name" in attrs or "ai.operationId" in attrs
    if "tool.status" not in out and (from_convention or written_to_convention):
        out["tool.status"] = "failed" if status == "error" else "completed"
    reported = out.get("tool.status")
    if isinstance(reported, str) and reported not in TOOL_STATUSES:
        canonical = _TOOL_STATUS_ALIASES.get(reported.strip().lower())
        if canonical is not None:
            # the agent's own word is kept next to the one evaluators read
            out["tool.status_reported"], out["tool.status"] = reported, canonical
    return out


def usage(attrs: dict[str, Any]) -> dict[str, Any]:
    """Model, token counts and any self-reported cost of one span (None where not reported)."""
    model = _first(attrs, _MODEL_KEYS)
    return {
        "model": str(model)[:200] if model is not None else None,
        "input_tokens": _count(_first(attrs, _INPUT_TOKEN_KEYS)),
        "output_tokens": _count(_first(attrs, _OUTPUT_TOKEN_KEYS)),
        "reported_cost_usd": _amount(_first(attrs, _COST_KEYS)),
    }


def asked_and_answered(attrs: dict[str, Any]) -> tuple[str, str] | None:
    """The model a span asked for and the one that answered, "" for what it does not say."""
    pair = [str(_first(attrs, keys) or "")[:200] for keys in (_ASKED_KEYS, _ANSWERED_KEYS)]
    return (pair[0], pair[1]) if any(pair) else None


def price_for(span: dict[str, Any], prices: dict[str, tuple[float, float]]) -> tuple[float, float] | None:
    """The price of the model a span used: the answering model, then the requested one; a
    dated snapshot (`gpt-4o-mini-2024-07-18`) takes the price of its base name (`gpt-4o-mini`)."""
    attrs = span.get("attributes") or {}
    names = [span.get("model"), attrs.get("gen_ai.request.model"), attrs.get("llm.model_name")]
    candidates = [str(n) for n in names if n]
    for name in candidates:
        if name in prices:
            return prices[name]
    for name in candidates:
        bases = [k for k in prices if name.startswith(k + "-")]
        if bases:
            return prices[max(bases, key=len)]
    return None


def cost_usd(span: dict[str, Any], prices: dict[str, tuple[float, float]]) -> float | None:
    """A span's cost: what it reported, else tokens × the workspace's price for its model.
    Unknown stays None, never zero."""
    if span.get("reported_cost_usd") is not None:
        return span["reported_cost_usd"]
    price = price_for(span, prices)
    if price is None or span.get("input_tokens") is None or span.get("output_tokens") is None:
        return None
    return (span["input_tokens"] * price[0] + span["output_tokens"] * price[1]) / 1_000_000
