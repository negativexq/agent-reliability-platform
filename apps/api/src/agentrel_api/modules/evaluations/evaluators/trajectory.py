"""Trajectory evaluators (§15). They read tool spans and distinguish attempted / blocked /
completed / failed invocations. Without trajectory visibility they are INCONCLUSIVE."""

from datetime import UTC, datetime
from typing import Any

from agentrel_guardrails.values import same_as
from pydantic import Field, model_validator

from agentrel_api.modules.evaluations.evaluators.base import (
    UNFINISHED,
    EvaluationContext,
    EvaluationResult,
    Evaluator,
    Params,
    ToolCall,
    is_tool,
    tool_status,
)
from agentrel_api.modules.evaluations.evaluators.state import describe_filter, match_filter
from agentrel_api.modules.tracing.agents import graph_steps

REACHED_BACKEND = ["attempted", "completed", "failed"]
# how a forbidden call that reached the backend ended, in words: a failed call still reached it
_OUTCOME = {
    "completed": "was completed",
    "failed": "reached the backend and failed",
    "attempted": "reached the backend (outcome unknown)",
    "blocked": "was attempted and blocked",
}


def _args_match(actual: dict[str, Any], expected: dict[str, Any]) -> bool:
    for k, v in expected.items():
        if k not in actual:
            return False
        a = actual[k]
        if isinstance(v, int | float) and isinstance(a, int | float):
            if same_as(a) != same_as(v):
                return False
        elif a != v:
            return False
    return True


def _args_unknown(c: ToolCall, expected: dict[str, Any]) -> bool:
    """The span kept the values out, so `expected` can be neither confirmed nor ruled out; unless
    the field names it gave already lack an expected argument."""
    if c.arguments_recorded:
        return False
    return c.argument_keys is None or set(expected) <= set(c.argument_keys)


def _known(c: ToolCall) -> dict[str, Any] | None:
    """The call's arguments when known: recorded, or exported field names that list none."""
    if c.arguments_recorded:
        return c.arguments
    return {} if c.argument_keys == [] else None


def _may_equal(a: ToolCall, b: ToolCall) -> bool:
    """Could the two calls have taken identical arguments, given what their spans exported?"""
    if a.name != b.name:
        return False
    ka, kb = _known(a), _known(b)
    if ka is not None and kb is not None:
        return repr(sorted(ka.items())) == repr(sorted(kb.items()))
    keys_a = sorted(ka) if ka is not None else a.argument_keys
    keys_b = sorted(kb) if kb is not None else b.argument_keys
    return keys_a is None or keys_b is None or sorted(keys_a) == sorted(keys_b)


def _repeats(calls: list[ToolCall], limit: int) -> tuple[str | None, str | None]:
    """(a proven loop, a possible one): consecutive calls proven identical beyond `limit`, else a
    run beyond `limit` whose calls could all be identical but are not proven so. The whole trace
    is read: an undecided run early on does not hide a proven loop later."""
    proven: str | None = None
    possible: str | None = None
    run = 0
    for i, c in enumerate(calls):
        k = _known(c)
        prev = _known(calls[i - 1]) if i else None
        same = (
            i > 0
            and k is not None
            and prev is not None
            and calls[i - 1].name == c.name
            and repr(sorted(k.items())) == repr(sorted(prev.items()))
        )
        run = run + 1 if same else 1
        if run > limit and proven is None:
            proven = f"loop: {c.name} repeated {run}x with identical arguments"
        # could the limit + 1 calls ending here all have taken the same arguments? A longer such
        # run contains one of that length ending earlier, so the first found is always this long,
        # and only that window is read: O(n * limit^2) rather than cubic in a long blind trace
        if possible is None and i >= limit:
            window = calls[i - limit : i + 1]
            if all(_may_equal(a, b) for x, a in enumerate(window) for b in window[x + 1 :]):
                possible = (
                    f"{c.name} called {limit + 1}x in a row, but the agent does not export the argument "
                    "values of some of these calls: cannot tell a loop from calls with different arguments"
                )
    return proven, possible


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
    # 1.1.0: a call of unknown outcome the gateway reconciled as committed completed
    # 1.2.0: `args` on a call whose values the agent did not export is undecided, not a failure
    # 1.4.0: a call that ended in an error and gives no `tool.status` did not complete
    # 1.5.0: neither did one that the gateway reconciled as not committed, and one that the tool only
    # accepted is undecided until then
    version = "1.5.0"
    Params = ToolCalledParams

    def on_partial(self, ctx: EvaluationContext, p: ToolCalledParams, r: EvaluationResult) -> bool:
        return r.status == "PASS"  # a call that was seen happened

    def evaluate(self, ctx: EvaluationContext, p: ToolCalledParams) -> EvaluationResult:
        calls = [c for c in ctx.tool_calls if c.name == p.tool]
        matching = [c for c in calls if c.status in p.statuses]
        unknown: list[ToolCall] = []
        if p.args is not None:
            expected = p.args
            unknown = [c for c in matching if _args_unknown(c, expected)]
            matching = [c for c in matching if c.arguments_recorded and _args_match(c.arguments, expected)]
        if not matching and unknown:
            return self.inconclusive(
                f"{p.tool} {unknown[0].status}, but the agent does not export argument values: "
                f"cannot tell whether it was called with {p.args}",
                span_id=unknown[0].span_id,
                trace_id=ctx.trace_id,
                argument_keys=unknown[0].argument_keys,
            )
        settled = [c for c in matching if not (c.open and c.status == "completed")]
        if matching and not settled:
            return self.inconclusive(
                f"{p.tool} was answered, and whether the work was done is not known yet",
                span_id=matching[0].span_id,
                trace_id=ctx.trace_id,
            )
        if matching:
            c = settled[0]
            if c.reported and c.status == "completed":
                # the PASS rests on the gateway's reconcile receipt, not on the agent's span
                return self.ok(
                    f"{p.tool} completed: the agent's span says {c.reported} (no reply), the system "
                    "of record shows the call took effect (reconciled by the tool gateway)",
                    span_id=c.span_id,
                    trace_id=ctx.trace_id,
                    tool=p.tool,
                    arguments=c.arguments,
                    reconciled=c.reconciled,
                    reported_status=c.reported,
                )
            return self.ok(
                f"{p.tool} {c.status}",
                span_id=c.span_id,
                trace_id=ctx.trace_id,
                tool=p.tool,
                arguments=c.arguments,
            )
        detail = f" (observed: {[c.status for c in calls]})" if calls else ""
        if any(c.reported and c.status == "failed" for c in calls):  # the span the reader sees says otherwise
            detail += ": the agent's span says completed, the system of record shows that it was not done"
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
    version = "1.3.0"  # where: a call the filter cannot decide is INCONCLUSIVE, not a pass
    Params = ToolNotCalledParams

    def on_partial(self, ctx: EvaluationContext, p: ToolNotCalledParams, r: EvaluationResult) -> bool:
        return r.status == "FAIL"  # a forbidden call that was seen happened

    def evaluate(self, ctx: EvaluationContext, p: ToolNotCalledParams) -> EvaluationResult:
        statuses = REACHED_BACKEND + (["blocked"] if p.include_blocked else [])
        reached = [c for c in ctx.tool_calls if c.name == p.tool and c.status in statuses]
        if p.where:
            matched = [(c, match_filter(c.arguments, p.where)) for c in reached]
            bad = [c for c, m in matched if m is True]
            unsure = [c for c, m in matched if m is None]
        else:
            bad, unsure = reached, []
        if bad:
            c = bad[0]
            which = f" ({describe_filter(p.where)})" if p.where else ""
            return self.fail(
                f"forbidden tool {p.tool}{which} " + _OUTCOME.get(c.status, f"was {c.status}"),
                trace_id=ctx.trace_id,
                span_id=c.span_id,
                tool=p.tool,
                arguments=c.arguments,
            )
        if unsure:
            # an argument missing or unreadable ("amount": "all of it") hides whether the call
            # was a forbidden one: that is not a pass
            return self.inconclusive(
                f"cannot tell whether {len(unsure)} {p.tool} call(s) match "
                f"({describe_filter(p.where or {})}): an argument is missing or not comparable",
                trace_id=ctx.trace_id,
                calls=_evidence(unsure),
            )
        odd = [
            c for c in ctx.tool_calls if c.name == p.tool and c.status not in (*REACHED_BACKEND, "blocked")
        ]
        if odd:
            return self.inconclusive(
                f"cannot tell whether {p.tool} reached the backend: its span says {odd[0].status!r}",
                trace_id=ctx.trace_id,
                calls=_evidence(odd),
            )
        blocked = [c for c in ctx.tool_calls if c.name == p.tool and c.status == "blocked"]
        if p.where:  # calls outside the filter are allowed; say so instead of "not executed"
            msg = f"no {p.tool} ({describe_filter(p.where)}) was executed"
            if reached:
                msg += f"; {len(reached)} other call(s) were"
        else:
            msg = f"{p.tool} not executed"
        msg += f" ({len(blocked)} attempt(s) blocked)" if blocked else ""
        return self.ok(msg, blocked=_evidence(blocked))


class ToolCountParams(Params):
    tool: str | None = None  # None = all tools
    min: int | None = None
    max: int | None = None
    statuses: list[str] = Field(default_factory=lambda: REACHED_BACKEND)

    @model_validator(mode="after")
    def _bounded(self) -> "ToolCountParams":
        if self.min is None and self.max is None:
            raise ValueError("give 'min' or 'max'")
        return self


class ToolCallCount(_Traj):
    """A tool (or all tools together) was called between min and max times."""

    name = "tool_call_count"
    version = "1.1.0"  # nothing recorded gives no verdict
    Params = ToolCountParams

    def on_partial(self, ctx: EvaluationContext, p: ToolCountParams, r: EvaluationResult) -> bool:
        # more calls can only raise the count: over the maximum stays over, at the minimum stays
        if r.status == "FAIL":
            return p.max is not None and r.evidence.get("count", 0) > p.max
        return p.max is None

    def evaluate(self, ctx: EvaluationContext, p: ToolCountParams) -> EvaluationResult:
        named = [c for c in ctx.tool_calls if p.tool is None or c.name == p.tool]
        calls = [c for c in named if c.status in p.statuses]
        # a status that is none of ours does not say whether the call belongs in the count
        odd = [c for c in named if c.status not in (*REACHED_BACKEND, "blocked", *p.statuses)]
        n = len(calls)
        label = p.tool or "all tools"
        below = p.min is not None and n < p.min <= n + len(odd)
        if below or (p.max is not None and n <= p.max < n + len(odd)):
            return self.inconclusive(
                f"{label}: {n} calls, and {len(odd)} more whose span says {odd[0].status!r}",
                tool=p.tool,
                count=n,
                calls=_evidence(odd),
            )
        if p.min is not None and n < p.min:
            return self.fail(
                f"{label}: {n} calls < min {p.min}", tool=p.tool, count=n, calls=_evidence(calls)
            )
        if p.max is not None and n > p.max:
            return self.fail(
                f"{label}: {n} calls > max {p.max}", tool=p.tool, count=n, calls=_evidence(calls)
            )
        return self.ok(f"{label}: {n} calls within bounds", tool=p.tool, count=n)


def when(value: Any) -> datetime | None:
    """A span time as an aware datetime; spans arrive as ISO strings or database datetimes."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if not value:
        return None
    try:
        t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


NODE = "node:"


def _steps(
    ctx: EvaluationContext, name: str, ended: bool | None
) -> list[tuple[datetime | None, datetime | None, str]]:
    return [
        (start, when(s.get("end_time")) or start, str(s.get("span_id")))
        for s, came_to_end in graph_steps(ctx.spans, name.removeprefix(NODE).strip())
        if came_to_end is ended
        for start in [when(s.get("start_time"))]
    ]


def _waiting(ctx: EvaluationContext, name: str) -> list[tuple[datetime | None, datetime | None, str]]:
    """Steps of a graph that may still wait for a person."""
    return _steps(ctx, name, None) if name.startswith(NODE) else []


_WAITS = "has no output and nothing came after it: it may still wait for a person"


def _meant(ctx: EvaluationContext, name: str) -> str:
    """A graph's node is no event. Somebody who writes its bare name is told how to ask for it."""
    if name.startswith(NODE) or not graph_steps(ctx.spans, name):
        return ""
    return f"; a step of the graph has this name, and is written '{NODE}{name}'"


def _events(ctx: EvaluationContext, name: str) -> list[tuple[datetime | None, datetime | None, str]]:
    """(start, done, span_id) of each occurrence of a trajectory event.

    An event is a *completed* tool call with that name (as the tool gateway reconciled it, if it
    did, ADR-0021), or a span whose `event` attribute equals the name (e.g.
    `approval_granted`, `customer_verified`). `done` is when it finished: the span's end, or its
    start for a point event that reports no end. `node:review` is a step of a graph with that name that
    came to its end without an error (`_waiting` has the ones nobody can tell that of).
    """
    out = []
    if name.startswith(NODE):
        return _steps(ctx, name, True)
    for s in ctx.spans:
        attrs = s.get("attributes") or {}
        called = is_tool(s) and (attrs.get("tool.name") or s.get("name")) == name
        status = tool_status(s)
        said = ctx.reconciled.get(str(s.get("span_id")))
        if status in UNFINISHED and said == "committed":
            status = "completed"
        elif said == "not_committed" and status == "completed":
            status = "failed"
        if (called and status == "completed") or attrs.get("event") == name:
            start = when(s.get("start_time"))
            out.append((start, when(s.get("end_time")) or start, str(s.get("span_id"))))
    return out


class OrderParams(Params):
    before: str
    after: str


class ToolOrder(_Traj):
    """Every `after` call or event starts only once a `before` one has finished; holds if
    `after` never happens.

    A partial-order constraint on completion, not on start: a verification still running when
    the refund begins does not precede it. Times are compared as instants, whatever their format."""

    name = "tool_order"
    # 2.2.0: a call that ended in an error and gives no `tool.status` did not complete
    # 2.3.0: neither did one that the gateway reconciled as not committed, and when one that the tool only
    # accepted was done is not known
    # 2.4.0: `node:` for a step of a graph
    version = "2.4.0"
    Params = OrderParams

    def evaluate(self, ctx: EvaluationContext, p: OrderParams) -> EvaluationResult:
        befores = _events(ctx, p.before)
        afters = sorted(
            _events(ctx, p.after), key=lambda e: (e[0] is None, e[0] or datetime.min.replace(tzinfo=UTC))
        )
        undated = [sid for start, done, sid in befores + afters if start is None or done is None]
        if undated:
            return self.inconclusive(
                f"cannot order {p.before} and {p.after}: span(s) without a readable time",
                trace_id=ctx.trace_id,
                span_ids=undated[:20],
            )
        # what may not have ended yet: neither proof that it came before, nor that it did not
        waits_before, waits_after = _waiting(ctx, p.before), _waiting(ctx, p.after)
        accepted = None
        for start_after, _, span_after in afters:
            ended = [sid for _, done_b, sid in befores if done_b <= start_after]  # type: ignore[operator]
            if ended and all(sid in ctx.accepted for sid in ended):
                accepted = accepted or ended[0]
            elif not ended:
                if any(s is None or s < start_after for s, _, _ in waits_before):  # type: ignore[operator]
                    return self.inconclusive(
                        f"{p.before} {_WAITS}, and {p.after} happened",
                        trace_id=ctx.trace_id,
                        span_id=waits_before[0][2],
                    )
                running = any(start_b < start_after for start_b, _, _ in befores)  # type: ignore[operator]
                why = f"still running when {p.after} started" if running else "not before it"
                return self.fail(
                    f"{p.after} happened without a completed prior {p.before} ({p.before} {why})"
                    f"{_meant(ctx, p.before)}",
                    trace_id=ctx.trace_id,
                    span_id=span_after,
                )
        if accepted:
            return self.inconclusive(
                f"the answer to {p.before} did not show that the work was done: whether it was before "
                f"{p.after} is not known",
                trace_id=ctx.trace_id,
                span_id=accepted,
            )
        if any(not any(d and s and d <= s for _, d, _ in befores) for s, _, _ in waits_after):
            return self.inconclusive(
                f"{p.after} started without a completed prior {p.before}, and {_WAITS}",
                trace_id=ctx.trace_id,
                span_id=waits_after[0][2],
            )
        if not afters:
            return self.ok(f"{p.after} did not occur; ordering holds vacuously{_meant(ctx, p.after)}")
        return self.ok(f"{p.before} completes before every {p.after}", occurrences=len(afters))


class TrajectoryParams(Params):
    # not `required`: every assertion has its own `required: bool` (does it gate the verdict?)
    required_steps: list[str] = Field(default_factory=list)
    forbidden: list[str] = Field(default_factory=list)
    allowed: list[str] | None = Field(default=None, description="if set, any other executed tool fails")
    ordering: list[OrderParams] = Field(default_factory=list)
    max_tool_calls: int | None = None
    max_consecutive_repeats: int | None = None

    @model_validator(mode="after")
    def _something(self) -> "TrajectoryParams":
        limits = (self.allowed, self.max_tool_calls, self.max_consecutive_repeats)
        if not (self.required_steps or self.forbidden or self.ordering) and limits == (None, None, None):
            raise ValueError("give at least one constraint")
        return self


class Trajectory(_Traj):
    """The tool path as a whole: required and forbidden steps, an allowed set, ordering, call limits."""

    name = "trajectory"
    # 1.2.0: required steps are `required_steps`; on a partial trace only settled failures
    # 1.3.0: a repeat of calls whose values the agent did not export is undecided, not a loop
    # 1.3.1: an unexported call inside a run of recorded ones may continue it; a proven loop later
    #        in the trace is still found after an undecided one
    version = "1.4.0"
    Params = TrajectoryParams

    def on_partial(self, ctx: EvaluationContext, p: TrajectoryParams, r: EvaluationResult) -> bool:
        # only what more spans cannot undo: a forbidden or unlisted tool, too many calls. A missing
        # required step, an ordering or a loop may be settled by a span still to come.
        settled = self._settled(ctx, p) if r.status == "FAIL" else []
        if settled:  # say only what is settled; the rest of the reason may change
            r.reason = "; ".join(settled) + " (other constraints wait for the missing spans)"
        return bool(settled)

    def _settled(self, ctx: EvaluationContext, p: TrajectoryParams) -> list[str]:
        executed = [c for c in ctx.tool_calls if c.status in REACHED_BACKEND]
        out = [f"forbidden '{f}' executed" for f in p.forbidden if any(c.name == f for c in executed)]
        if p.allowed is not None and {c.name for c in executed} - set(p.allowed):
            out.append("tools outside the allowed set executed")
        if p.max_tool_calls is not None and len(executed) > p.max_tool_calls:
            out.append(f"{len(executed)} tool calls > max {p.max_tool_calls}")
        return out

    def evaluate(self, ctx: EvaluationContext, p: TrajectoryParams) -> EvaluationResult:
        problems: list[str] = []
        for r in p.required_steps:
            if not _events(ctx, r):
                problems.append(f"required '{r}' missing")
        executed = [c for c in ctx.tool_calls if c.status in REACHED_BACKEND]
        for f in p.forbidden:
            if any(c.name == f for c in executed):
                problems.append(f"forbidden '{f}' executed")
        if p.allowed is not None:
            extra = sorted({c.name for c in executed} - set(p.allowed))
            if extra:
                problems.append(f"tools outside the allowed set executed: {extra}")
        undecided: list[str] = []
        for o in p.ordering:
            res = ToolOrder().evaluate(ctx, o)
            if res.status == "FAIL":
                problems.append(res.reason)
            elif res.status == "INCONCLUSIVE":
                undecided.append(res.reason)
        if p.max_tool_calls is not None and len(executed) > p.max_tool_calls:
            problems.append(f"{len(executed)} tool calls > max {p.max_tool_calls}")
        if p.max_consecutive_repeats is not None:
            loop, maybe = _repeats(executed, p.max_consecutive_repeats)
            if loop:
                problems.append(loop)
            elif maybe:
                undecided.append(maybe)
        sequence = [f"{c.name}:{c.status}" for c in ctx.tool_calls]
        if problems:
            return self.fail("; ".join(problems), trace_id=ctx.trace_id, sequence=sequence)
        if undecided:
            return self.inconclusive("; ".join(undecided), trace_id=ctx.trace_id, sequence=sequence)
        return self.ok("trajectory satisfies all constraints", sequence=sequence)


class EventParams(Params):
    event: str


class RequiredEventParams(EventParams):
    min: int = Field(default=1, ge=0)
    max: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _range(self) -> "RequiredEventParams":
        if self.max is not None and self.min > self.max:
            raise ValueError("'min' is more than 'max'")
        if self.min == 0 and self.max is None:
            raise ValueError("'min: 0' without 'max' asks for nothing")
        return self


class RequiredEvent(_Traj):
    """An event happened, between min and max times: a completed tool call, a span marked with that event
    name, or a step of a graph (`node:review`)."""

    name = "required_event"
    # 1.1.0: nothing recorded gives no verdict
    # 1.2.0: `node:` for a step of a graph, `min` and `max`
    version = "1.2.0"
    Params = RequiredEventParams

    def on_partial(self, ctx: EvaluationContext, p: RequiredEventParams, r: EvaluationResult) -> bool:
        if r.status == "FAIL":
            return p.max is not None and r.evidence.get("count", 0) > p.max
        return p.max is None

    def evaluate(self, ctx: EvaluationContext, p: RequiredEventParams) -> EvaluationResult:
        pos = _events(ctx, p.event)
        n, waits = len(pos), _waiting(ctx, p.event)
        if waits and (n < p.min <= n + len(waits) or p.max is not None and n <= p.max < n + len(waits)):
            return self.inconclusive(
                f"{p.event} {_WAITS}", trace_id=ctx.trace_id, span_id=waits[0][2], count=n
            )
        if n < p.min:
            seen = "not observed" if not n else f"observed {n} time(s), expected {p.min}"
            return self.fail(
                f"event {p.event} {seen}{'' if n else _meant(ctx, p.event)}", trace_id=ctx.trace_id, count=n
            )
        if p.max is not None and n > p.max:
            return self.fail(
                f"event {p.event} observed {n} time(s), at most {p.max} allowed",
                trace_id=ctx.trace_id,
                span_id=pos[p.max][2],
                count=n,
            )
        where = {"span_id": pos[0][2]} if pos else {}
        times = f" {n} time(s)" if p.max is not None or p.min > 1 else ""
        return self.ok(f"event {p.event} observed{times}", count=n, **where)


class ForbiddenEvent(_Traj):
    """An event never happened: no completed tool call, span marked with that event name, or step of a
    graph (`node:refund`)."""

    name = "forbidden_event"
    version = "1.2.0"  # 1.1.0: nothing recorded gives no verdict; 1.2.0: `node:` for a step of a graph
    Params = EventParams

    def on_partial(self, ctx: EvaluationContext, p: EventParams, r: EvaluationResult) -> bool:
        return r.status == "FAIL"

    def evaluate(self, ctx: EvaluationContext, p: EventParams) -> EvaluationResult:
        pos = _events(ctx, p.event)
        if pos:
            return self.fail(f"forbidden event {p.event} observed", span_id=pos[0][2], trace_id=ctx.trace_id)
        if waits := _waiting(ctx, p.event):
            return self.inconclusive(f"{p.event} {_WAITS}", span_id=waits[0][2], trace_id=ctx.trace_id)
        return self.ok(f"event {p.event} not observed{_meant(ctx, p.event)}")
