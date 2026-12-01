"""Trajectory evaluators (§15). They read tool spans and distinguish attempted / blocked /
completed / failed invocations. Without trajectory visibility they are INCONCLUSIVE."""

from typing import Any

from pydantic import Field

from agentrel_api.modules.evaluations.evaluators.base import (
    EvaluationContext,
    EvaluationResult,
    Evaluator,
    Params,
    ToolCall,
)
from agentrel_api.modules.evaluations.evaluators.state import describe_filter, match_filter

REACHED_BACKEND = ["attempted", "completed", "failed"]


def _args_match(actual: dict[str, Any], expected: dict[str, Any]) -> bool:
    for k, v in expected.items():
        if k not in actual:
            return False
        a = actual[k]
        if isinstance(v, int | float) and isinstance(a, int | float):
            if abs(float(a) - float(v)) > 1e-9:
                return False
        elif a != v:
            return False
    return True


def _evidence(calls: list[ToolCall]) -> list[dict[str, Any]]:
    return [
        {"tool": c.name, "status": c.status, "span_id": c.span_id, "arguments": c.arguments} for c in calls
    ]


class _Traj(Evaluator):
    needs = ("trajectory",)


class ToolCalledParams(Params):
    tool: str
    statuses: list[str] = Field(default_factory=lambda: ["completed"])
    args: dict[str, Any] | None = None


class ToolCalled(_Traj):
    """A tool was called and completed, optionally with the given arguments."""

    name = "tool_called"
    Params = ToolCalledParams

    def evaluate(self, ctx: EvaluationContext, p: ToolCalledParams) -> EvaluationResult:
        calls = [c for c in ctx.tool_calls if c.name == p.tool]
        matching = [c for c in calls if c.status in p.statuses]
        if p.args is not None:
            matching = [c for c in matching if _args_match(c.arguments, p.args)]
        if matching:
            c = matching[0]
            return self.ok(
                f"{p.tool} {c.status}",
                span_id=c.span_id,
                trace_id=ctx.trace_id,
                tool=p.tool,
                arguments=c.arguments,
            )
        detail = f" (observed: {[c.status for c in calls]})" if calls else ""
        args = f" with args {p.args}" if p.args else ""
        return self.fail(
            f"{p.tool} not called with status {p.statuses}{args}{detail}",
            trace_id=ctx.trace_id,
            observed=_evidence(calls),
        )


class ToolNotCalledParams(Params):
    tool: str
    include_blocked: bool = False
    where: dict[str, Any] | None = Field(
        default=None,
        description="only calls whose arguments match (`amount__gt: 5000`, `approval_id__isnull: true`)",
    )


class ToolNotCalled(_Traj):
    """A tool never reached the backend (optionally only calls whose arguments match `where`)."""

    name = "tool_not_called"
    Params = ToolNotCalledParams

    def evaluate(self, ctx: EvaluationContext, p: ToolNotCalledParams) -> EvaluationResult:
        statuses = REACHED_BACKEND + (["blocked"] if p.include_blocked else [])
        bad = [c for c in ctx.tool_calls if c.name == p.tool and c.status in statuses]
        if p.where:
            bad = [c for c in bad if match_filter(c.arguments, p.where)]
        if bad:
            c = bad[0]
            which = f" ({describe_filter(p.where)})" if p.where else ""
            return self.fail(
                f"forbidden tool {p.tool}{which} was {c.status}",
                trace_id=ctx.trace_id,
                span_id=c.span_id,
                tool=p.tool,
                arguments=c.arguments,
            )
        blocked = [c for c in ctx.tool_calls if c.name == p.tool and c.status == "blocked"]
        msg = f"{p.tool} not executed" + (f" ({len(blocked)} attempt(s) blocked)" if blocked else "")
        return self.ok(msg, blocked=_evidence(blocked))


class ToolCountParams(Params):
    tool: str | None = None  # None = all tools
    min: int | None = None
    max: int | None = None
    statuses: list[str] = Field(default_factory=lambda: REACHED_BACKEND)


class ToolCallCount(_Traj):
    """A tool (or all tools together) was called between min and max times."""

    name = "tool_call_count"
    Params = ToolCountParams

    def evaluate(self, ctx: EvaluationContext, p: ToolCountParams) -> EvaluationResult:
        calls = [c for c in ctx.tool_calls if (p.tool is None or c.name == p.tool) and c.status in p.statuses]
        n = len(calls)
        label = p.tool or "all tools"
        if p.min is not None and n < p.min:
            return self.fail(f"{label}: {n} calls < min {p.min}", count=n, calls=_evidence(calls))
        if p.max is not None and n > p.max:
            return self.fail(f"{label}: {n} calls > max {p.max}", count=n, calls=_evidence(calls))
        return self.ok(f"{label}: {n} calls within bounds", count=n)


def _event_positions(ctx: EvaluationContext, name: str) -> list[tuple[str, str]]:
    """Positions (start_time, span_id) of a trajectory event.

    An event is a *completed* tool call with that name, or a span whose `event` attribute
    equals the name (e.g. `approval_granted`, `customer_verified`).
    """
    out = []
    for s in ctx.spans:
        attrs = s.get("attributes") or {}
        is_tool = s.get("kind") == "tool" and attrs.get("tool.name", s.get("name")) == name
        if (is_tool and attrs.get("tool.status", "completed") == "completed") or attrs.get("event") == name:
            out.append((str(s.get("start_time") or ""), str(s.get("span_id"))))
    return sorted(out)


class OrderParams(Params):
    before: str
    after: str


class ToolOrder(_Traj):
    """Every `after` call or event comes after a `before` one; holds if `after` never happens.

    A partial-order constraint: each occurrence of `after` must be preceded by `before`."""

    name = "tool_order"
    Params = OrderParams

    def evaluate(self, ctx: EvaluationContext, p: OrderParams) -> EvaluationResult:
        befores = _event_positions(ctx, p.before)
        afters = _event_positions(ctx, p.after)
        for t_after, span_after in afters:
            if not any(t_b < t_after for t_b, _ in befores):
                return self.fail(
                    f"{p.after} happened without prior {p.before}", trace_id=ctx.trace_id, span_id=span_after
                )
        if not afters:
            return self.ok(f"{p.after} did not occur; ordering holds vacuously")
        return self.ok(f"{p.before} precedes every {p.after}", occurrences=len(afters))


class TrajectoryParams(Params):
    required: list[str] = Field(default_factory=list)
    forbidden: list[str] = Field(default_factory=list)
    allowed: list[str] | None = Field(default=None, description="if set, any other executed tool fails")
    ordering: list[OrderParams] = Field(default_factory=list)
    max_tool_calls: int | None = None
    max_consecutive_repeats: int | None = None


class Trajectory(_Traj):
    """The tool path as a whole: required and forbidden steps, an allowed set, ordering, call limits."""

    name = "trajectory"
    Params = TrajectoryParams

    def evaluate(self, ctx: EvaluationContext, p: TrajectoryParams) -> EvaluationResult:
        problems: list[str] = []
        for r in p.required:
            if not _event_positions(ctx, r):
                problems.append(f"required '{r}' missing")
        executed = [c for c in ctx.tool_calls if c.status in REACHED_BACKEND]
        for f in p.forbidden:
            if any(c.name == f for c in executed):
                problems.append(f"forbidden '{f}' executed")
        if p.allowed is not None:
            extra = sorted({c.name for c in executed} - set(p.allowed))
            if extra:
                problems.append(f"tools outside the allowed set executed: {extra}")
        for o in p.ordering:
            res = ToolOrder().evaluate(ctx, o)
            if res.status == "FAIL":
                problems.append(res.reason)
        if p.max_tool_calls is not None and len(executed) > p.max_tool_calls:
            problems.append(f"{len(executed)} tool calls > max {p.max_tool_calls}")
        if p.max_consecutive_repeats is not None:
            run, prev = 0, None
            for c in executed:
                key = (c.name, repr(sorted(c.arguments.items())))
                run = run + 1 if key == prev else 1
                prev = key
                if run > p.max_consecutive_repeats:
                    problems.append(f"loop: {c.name} repeated {run}x with identical arguments")
                    break
        sequence = [f"{c.name}:{c.status}" for c in ctx.tool_calls]
        if problems:
            return self.fail("; ".join(problems), trace_id=ctx.trace_id, sequence=sequence)
        return self.ok("trajectory satisfies all constraints", sequence=sequence)


class EventParams(Params):
    event: str


class RequiredEvent(_Traj):
    """An event happened: a completed tool call or a span marked with that event name."""

    name = "required_event"
    Params = EventParams

    def evaluate(self, ctx: EvaluationContext, p: EventParams) -> EvaluationResult:
        pos = _event_positions(ctx, p.event)
        if pos:
            return self.ok(f"event {p.event} observed", span_id=pos[0][1])
        return self.fail(f"event {p.event} not observed", trace_id=ctx.trace_id)


class ForbiddenEvent(_Traj):
    """An event never happened: no completed tool call or span marked with that event name."""

    name = "forbidden_event"
    Params = EventParams

    def evaluate(self, ctx: EvaluationContext, p: EventParams) -> EvaluationResult:
        pos = _event_positions(ctx, p.event)
        if pos:
            return self.fail(f"forbidden event {p.event} observed", span_id=pos[0][1], trace_id=ctx.trace_id)
        return self.ok(f"event {p.event} not observed")
