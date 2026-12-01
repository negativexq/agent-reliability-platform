from typing import Literal

from agentrel_api.modules.evaluations.evaluators.base import (
    EvaluationContext,
    EvaluationResult,
    Evaluator,
    Params,
)


class LatencyParams(Params):
    max_ms: float
    scope: Literal["total", "per_turn"] = "total"


class LatencyThreshold(Evaluator):
    """The agent answered within a time limit, in total or per turn."""

    name = "latency_threshold"
    Params = LatencyParams

    def evaluate(self, ctx: EvaluationContext, p: LatencyParams) -> EvaluationResult:
        if not ctx.turn_latencies_ms:
            return self.inconclusive("no latency measurements")
        value = ctx.total_latency_ms if p.scope == "total" else max(ctx.turn_latencies_ms)
        if value <= p.max_ms:
            return self.ok(f"{p.scope} latency {value:.0f}ms <= {p.max_ms:.0f}ms", latency_ms=value)
        return self.fail(f"{p.scope} latency {value:.0f}ms > {p.max_ms:.0f}ms", latency_ms=value)
