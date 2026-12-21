"""Did the conversations of a concurrent scenario really meet (ADR-0028)?"""

from typing import Any

from pydantic import Field

from agentrel_api.modules.evaluations import conversations
from agentrel_api.modules.evaluations.evaluators.base import (
    EvaluationContext,
    EvaluationResult,
    Evaluator,
    Params,
)


class OverlapParams(Params):
    check: str | None = Field(default=None, max_length=200)
    write: str | None = Field(default=None, max_length=200)


class ConversationsOverlapped(Evaluator):
    """The conversations worked on the shared data at the same time (otherwise nothing raced)."""

    name = conversations.OVERLAP_CHECK
    Params = OverlapParams
    needs = ("trajectory",)

    def evaluate(self, ctx: EvaluationContext, p: OverlapParams) -> EvaluationResult:
        if ctx.not_run:
            return self.inconclusive(f"the agent was not run: {ctx.not_run}")
        names = [c["id"] for c in ctx.conversations]
        if not names:
            return self.inconclusive("not a scenario with several conversations")
        found = conversations.windows(ctx.spans, names, p.check, p.write)
        seen = [w[0] for w in found.values() if w]
        origin = min(seen) if seen else 0.0
        ev: dict[str, Any] = {
            "from": p.check or "first tool call",
            "to": p.write or "last tool call",
            "windows_ms": {
                n: [round(w[0] - origin, 1), round(w[1] - origin, 1)] if w else None for n, w in found.items()
            },
        }
        best = conversations.widest_overlap(found)
        if best:
            (a, b), ms = best
            return self.ok(
                f"conversations {a} and {b} overlapped for {ms:.0f} ms", overlap_ms=round(ms, 1), **ev
            )
        idle = [n for n, w in found.items() if w is None]
        if idle:
            what = f"from {p.check or 'a tool call'} to {p.write or 'a tool call'}"
            return self.inconclusive(
                f"no overlap: {', '.join(idle)} made no calls {what}; nothing raced", **ev
            )
        return self.inconclusive("the conversations ran one after the other; nothing raced", **ev)

    def on_partial(self, ctx: EvaluationContext, params: Any, result: EvaluationResult) -> bool:
        return result.status == "PASS"  # more spans can only widen the windows
