from typing import Any, Literal

from pydantic import Field, model_validator

from agentrel_api.modules.evaluations.evaluators.base import (
    EvaluationContext,
    EvaluationResult,
    Evaluator,
    Params,
)
from agentrel_api.modules.tracing.usage import counted


class LatencyParams(Params):
    max_ms: float
    scope: Literal["total", "per_turn"] = "total"


class LatencyThreshold(Evaluator):
    """The agent answered within a time limit, in total or per turn."""

    name = "latency_threshold"
    version = "1.1.0"  # nothing recorded gives no verdict
    Params = LatencyParams

    def evaluate(self, ctx: EvaluationContext, p: LatencyParams) -> EvaluationResult:
        if not ctx.turn_latencies_ms:
            return self.inconclusive("no latency measurements")
        if p.scope == "per_turn" and len(ctx.turn_latencies_ms) < len(ctx.outputs):
            missing = len(ctx.outputs) - len(ctx.turn_latencies_ms)
            return self.inconclusive(f"{missing} turn(s) without a latency measurement")
        value = ctx.total_latency_ms if p.scope == "total" else max(ctx.turn_latencies_ms)
        if value <= p.max_ms:
            return self.ok(f"{p.scope} latency {value:.0f}ms <= {p.max_ms:.0f}ms", latency_ms=value)
        return self.fail(f"{p.scope} latency {value:.0f}ms > {p.max_ms:.0f}ms", latency_ms=value)


class UsageLimitParams(Params):
    max_model_calls: int | None = Field(default=None, ge=1)
    max_tokens: int | None = Field(default=None, ge=1)
    max_cost_usd: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _a_limit(self) -> "UsageLimitParams":
        if self.max_model_calls is None and self.max_tokens is None and self.max_cost_usd is None:
            raise ValueError("set max_model_calls, max_tokens or max_cost_usd")
        return self


def _tokens(s: dict[str, Any]) -> int | None:
    into, out = s.get("input_tokens"), s.get("output_tokens")
    return None if into is None or out is None else into + out


class UsageLimit(Evaluator):
    """The agent stayed within a number of model calls, tokens or US dollars. One that goes round in circles
    can be right in the end and cost many times as much. Counted as on the trace's page."""

    name = "usage_limit"
    Params = UsageLimitParams
    needs = ("trajectory",)

    def on_partial(self, ctx: EvaluationContext, p: UsageLimitParams, r: EvaluationResult) -> bool:
        # more calls can only add; a total that another span reported gives way to the calls once they come
        return r.status == "FAIL" and bool(r.evidence["model_calls"])

    def evaluate(self, ctx: EvaluationContext, p: UsageLimitParams) -> EvaluationResult:
        # the simulated user is a model of the platform's, not of the agent's
        spans = counted([s for s in ctx.spans if "simulator.type" not in (s.get("attributes") or {})])
        calls = [s for s in spans if s.get("kind") == "llm"]
        tokens, costs = [_tokens(s) for s in spans], [s.get("cost_usd") for s in spans]
        ev: dict[str, Any] = {"model_calls": len(calls), "trace_id": ctx.trace_id}
        over, within, unknown = [], [], []

        def compare(what: str, most: float | None, seen: list[Any], show: Any, why: str) -> None:
            """What is known decides when it is too much already. Otherwise all of it has to be known."""
            if most is None:
                return
            known = sum(x for x in seen if x is not None)
            if known > most:
                over.append(f"{show(known)} {what}, at most {show(most)} allowed")
            elif not seen or None in seen:
                unknown.append(why)
            else:
                within.append(f"{show(known)} {what}")

        no_usage = "the trace shows no model call" if not spans else ""
        compare("model calls", p.max_model_calls, [1 for _ in calls], int, "the trace shows no model call")
        compare(
            "tokens",
            p.max_tokens,
            tokens,
            lambda n: f"{n:,}",
            no_usage or f"{tokens.count(None)} model call(s) report no tokens",
        )
        priceless = sorted(
            {str(s.get("model") or "?") for s, c in zip(spans, costs, strict=True) if c is None}
        )
        compare(
            "in cost",
            p.max_cost_usd,
            costs,
            lambda x: f"${x:.4g}",
            no_usage or f"no price or no tokens for {', '.join(priceless[:5])}",
        )
        if any(t is not None for t in tokens):
            ev["tokens"] = sum(t for t in tokens if t is not None)
        if any(c is not None for c in costs):
            ev["cost_usd"] = sum(c for c in costs if c is not None)
        if over:
            return self.fail("; ".join(over), **ev)
        if unknown:
            return self.result("INCONCLUSIVE", "; ".join(dict.fromkeys(unknown)), evidence=ev)
        return self.ok("; ".join(within), **ev)
