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
