"""Trajectory evaluators (§15). They read tool spans and distinguish attempted / blocked /
completed / failed invocations. Without trajectory visibility they are INCONCLUSIVE."""

import contextlib
import json
from datetime import UTC, datetime
from typing import Annotated, Any, NamedTuple

from agentrel_guardrails.values import same_as
from pydantic import AfterValidator, Field, StringConstraints, model_validator

from agentrel_api.core import templating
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
from agentrel_api.modules.evaluations.evaluators.state import (
    describe_filter,
    is_null,
    known_operators,
    match_filter,
)
from agentrel_api.modules.tracing import genai
from agentrel_api.modules.tracing.agents import graph_steps
from agentrel_api.modules.tracing.messages import HIDDEN, unwrapped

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
STEP = "step:"


def _known_step(name: str) -> str:
    """The steps the conventions name are a closed list: a misspelt one would never be seen, and a check
    that forbids it would always pass."""
    if name.startswith(STEP) and name.removeprefix(STEP).strip() not in genai.STEP_NAMES:
        raise ValueError(f"{name!r} is no step the conventions name; known are {', '.join(genai.STEP_NAMES)}")
    return name


EventName = Annotated[str, AfterValidator(_known_step)]


class Event(NamedTuple):
    """One time something happened. `done` is when it finished: the span's end, or its start for a point
    event that reports no end."""

    start: datetime | None
    done: datetime | None
    span_id: str
    span: dict[str, Any]


def _event(span: dict[str, Any]) -> Event:
    start = when(span.get("start_time"))
    return Event(start, when(span.get("end_time")) or start, str(span.get("span_id")), span)


def _is_call(span: dict[str, Any], name: str) -> bool:
    return is_tool(span) and ((span.get("attributes") or {}).get("tool.name") or span.get("name")) == name


def _status(ctx: EvaluationContext, span: dict[str, Any]) -> str:
    """How a tool call ended, as the tool gateway reconciled it if it did (ADR-0021)."""
    status, said = tool_status(span), ctx.reconciled.get(str(span.get("span_id")))
    if status not in (*UNFINISHED, "completed") or said is None:
        return status
    return "completed" if said == "committed" else "failed"


def _steps(ctx: EvaluationContext, name: str, ended: bool | None) -> list[Event]:
    steps = graph_steps(ctx.spans, name.removeprefix(NODE).strip())
    return [_event(s) for s, came_to_end in steps if came_to_end is ended]


def _named_steps(ctx: EvaluationContext, name: str) -> list[Event]:
    """Steps of this operation or kind that ended without an error. A search or a write that a library
    records again inside the framework's own span of it is one step."""
    found = {
        str(s.get("span_id")): s for s in ctx.spans if s.get("status") != "error" and genai.is_step(s, name)
    }
    return [
        _event(s)
        for s in found.values()
        if not (genai.step_kind(name) in ("memory", "retrieval") and str(s.get("parent_span_id")) in found)
    ]


def _waiting(ctx: EvaluationContext, name: str) -> list[Event]:
    """Steps of a graph that may still wait for a person."""
    return _steps(ctx, name, None) if name.startswith(NODE) else []


_WAITS = "has no output and nothing came after it: it may still wait for a person"


def _perhaps(ctx: EvaluationContext, name: str) -> tuple[list[Event], str]:
    """What may have happened, and why nobody can tell: a step that may wait, a call that was sent and whose
    end is not known."""
    if name.startswith(NODE):
        return _waiting(ctx, name), _WAITS
    if name.startswith(STEP):
        return [], ""
    ends = ("completed", "failed", "blocked")
    sent = [_event(s) for s in ctx.spans if _is_call(s, name) and _status(ctx, s) not in ends]
    return sent, "was sent, and what became of it is not known"


def _meant(ctx: EvaluationContext, name: str) -> str:
    """A graph's node or a memory search is no event. Somebody who writes its bare name is told how to ask
    for it."""
    if name.startswith(NODE):
        return ""
    if name.startswith(STEP):
        kind = genai.step_kind(name.removeprefix(STEP).strip())
        if any(genai.step_kind(genai.operation(s.get("attributes") or {})) == kind for s in ctx.spans):
            return ""
        said = any(s.get("kind") == kind for s in ctx.spans)
        return "" if said else f"; the trace has no {kind} step at all, which may mean it reports none"
    if name in genai.STEP_NAMES and _named_steps(ctx, name):
        return f"; a step of the agent has this name, and is written '{STEP}{name}'"
    if not graph_steps(ctx.spans, name):
        return ""
    return f"; a step of the graph has this name, and is written '{NODE}{name}'"


def _events(ctx: EvaluationContext, name: str) -> list[Event]:
    """Each occurrence of a trajectory event: a *completed* tool call with that name, or a span whose `event`
    attribute equals the name (e.g. `approval_granted`, `customer_verified`). `node:review` is a step of a
    graph with that name that came to its end without an error (`_waiting` has the ones nobody can tell
    that of). `step:search_memory` is a step the conventions name, by its operation or its kind."""
    if name.startswith(NODE):
        return _steps(ctx, name, True)
    if name.startswith(STEP):
        return _named_steps(ctx, name.removeprefix(STEP).strip())
    return [
        _event(s)
        for s in ctx.spans
        if (_is_call(s, name) and _status(ctx, s) == "completed")
        or (s.get("attributes") or {}).get("event") == name
    ]


def _data(value: Any) -> Any:
    """What a step wrote down, as it is: a step's update may hold messages beside its decision."""
    if isinstance(value, str):
        with contextlib.suppress(ValueError, RecursionError):
            return json.loads(value)
    return value


def _answers(span: dict[str, Any]) -> list[Any]:
    """What a tool answered, a step of a graph returned or an event was marked with. The first that has a
    field counts."""
    attrs = span.get("attributes") or {}
    if is_tool(span):
        found = [unwrapped(attrs.get("tool.result"))]
    else:
        out = attrs.get("output.value")
        found = [_data(out), unwrapped(out), attrs if attrs.get("event") else None]
    return [f for f in found if f is not None]


# An answer that is one word and has no fields. LangChain's instrumentation writes a step's only field like
# this, `{"decision": "reject"}` as `reject`: which field it was is lost, and nobody guesses it
WHOLE = "answer"


def _fields(answer: Any, condition: dict[str, Any]) -> dict[str, Any] | None:
    if isinstance(answer, dict):
        return answer
    whole = not isinstance(answer, list) and "[truncated]" not in str(answer)
    return {WHOLE: answer} if whole and all(k.partition("__")[0] == WHOLE for k in condition) else None


def _hidden(value: Any) -> bool:
    return isinstance(value, str) and value in HIDDEN


def _says(span: dict[str, Any], condition: dict[str, Any]) -> bool | None:
    """Whether its answer meets the condition; None when the answer does not tell."""
    fields = [key.partition("__")[0] for key in condition]
    for said in _answers(span):
        if (answer := _fields(said, condition)) is None:
            continue
        if any(_hidden(templating.lookup(answer, f, None)) for f in fields):
            return None
        if (met := match_filter(answer, condition)) is not None:
            return met
    return None


def _about(span: dict[str, Any], field: str) -> str | None:
    """Which one it was about: what it was given or answered under this name, None when that is not seen.
    As a text: an order `1001` is the order `"1001"`."""
    attrs = span.get("attributes") or {}
    given = [attrs.get("tool.arguments")] if is_tool(span) else []
    for data in (*given, *_answers(span), _data(attrs.get("input.value"))):
        value = templating.lookup(data, field, None) if isinstance(data, dict) else None
        if not is_null(value) and not _hidden(value):
            return value if isinstance(value, str) else json.dumps(value, sort_keys=True, default=str)
    return None


class OrderParams(Params):
    before: EventName
    after: EventName
    only_if: Annotated[dict[str, Any], AfterValidator(known_operators)] | None = Field(
        default=None,
        min_length=1,
        description="what the last answer of `before` has to say, e.g. approved: true (`answer`: all of it)",
    )
    same: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)] | None = (
        Field(
            default=None, description="a field that both have, e.g. order_id: `before` counts for its own one"
        )
    )


class _Befores:
    """What happened before, each answer read once: a trace can have thousands of steps."""

    def __init__(self, ctx: EvaluationContext, p: OrderParams) -> None:
        self.all = _events(ctx, p.before)
        self._ctx, self._condition = ctx, p.only_if or {}
        self._said: dict[str, bool | None] = {}
        self._own: dict[str | None, list[Event]] = {}
        for b in self.all if p.same else ():
            self._own.setdefault(_about(b.span, p.same or ""), []).append(b)

    def about(self, one: str | None) -> tuple[list[Event], list[Event]]:
        """(those about this one, those that do not show which one they were about)"""
        return ([], self.all) if one is None else (self._own.get(one, []), self._own.get(None, []))

    def said(self, b: Event) -> bool | None:
        """Whether its answer has what `only_if` asks for. Work that was only accepted has no answer yet."""
        if b.span_id not in self._said:
            open_ = b.span_id in self._ctx.accepted
            self._said[b.span_id] = None if open_ else _says(b.span, self._condition)
        return self._said[b.span_id]


class ToolOrder(_Traj):
    """Every `after` call or event starts only once a `before` one has finished, and with `only_if` once its
    answer said so; holds if `after` never happens.

    A partial-order constraint on completion, not on start: a verification still running when
    the refund begins does not precede it. Times are compared as instants, whatever their format.

    Of several answers the last one counts: one that was given is replaced by one that was asked for after it.
    Answers given at the same time stand side by side, and all of them have to say yes."""

    name = "tool_order"
    # 2.2.0: a call that ended in an error and gives no `tool.status` did not complete
    # 2.3.0: neither did one that the gateway reconciled as not committed, and when one that the tool only
    # accepted was done is not known
    # 2.4.0: `node:` for a step of a graph
    # 3.0.0: `only_if` and `same`; an `after` that was sent and may have happened no longer reads as "did not
    # occur"; a certain failure is found behind an uncertain case
    # 3.1.0: `step:` for a step the conventions name
    version = "3.1.0"
    Params = OrderParams

    def evaluate(self, ctx: EvaluationContext, p: OrderParams) -> EvaluationResult:
        befores = _Befores(ctx, p)
        afters = sorted(_events(ctx, p.after), key=lambda e: (e.start is None, e.start or _LONG_AGO))
        undated = [e.span_id for e in befores.all + afters if e.start is None or e.done is None]
        if undated:
            return self.inconclusive(
                f"cannot order {p.before} and {p.after}: span(s) without a readable time",
                trace_id=ctx.trace_id,
                span_ids=undated[:20],
            )
        open_: EvaluationResult | None = None
        for e in afters:
            r = self._holds(ctx, p, befores, e, "happened")
            if r and r.status == "FAIL":
                return r
            open_ = open_ or r
        maybe, why = _perhaps(ctx, p.after)
        for e in maybe:
            if e.start is None:
                r = self.inconclusive(f"{p.after} has no readable time", span_id=e.span_id)
            else:
                r = self._holds(ctx, p, befores, e, "started")
            if r:
                open_ = open_ or self.inconclusive(f"{r.reason}, and {p.after} {why}", **r.evidence)
        if open_:
            return open_
        if not afters:
            return self.ok(f"{p.after} did not occur; ordering holds vacuously{_meant(ctx, p.after)}")
        said = f", and its last answer had {describe_filter(p.only_if)}" if p.only_if else ""
        return self.ok(f"{p.before} completes before every {p.after}{said}", occurrences=len(afters))

    def _holds(
        self, ctx: EvaluationContext, p: OrderParams, befores: _Befores, after: Event, happened: str
    ) -> EvaluationResult | None:
        """None when the order holds for this one `after`."""
        assert after.start is not None
        where = {"trace_id": ctx.trace_id, "span_id": after.span_id}
        own, unclear, of = befores.all, list[Event](), ""
        if p.same:
            one = _about(after.span, p.same)
            of = f" for {p.same} {one!r}"[:120] if one is not None else ""
            own, unclear = befores.about(one)
        ended = [b for b in own if b.done and b.done <= after.start]
        # one of them may have been about this one: the only one, or the one with the last answer
        since = max((b.start for b in ended if b.start), default=_LONG_AGO)
        perhaps = [b for b in unclear if b.done and since <= b.done <= after.start]
        if perhaps and (p.only_if or not ended):
            return self.inconclusive(
                f"{p.after} {happened}{of}, and the trace does not show which {p.same} "
                f"{p.before if of else p.after} was about",
                **where,
            )
        if not ended:
            # what may not have ended yet: neither proof that it came before, nor that it did not
            waits = _waiting(ctx, p.before)
            if any(w.start is None or w.start < after.start for w in waits):
                return self.inconclusive(
                    f"{p.before} {_WAITS}, and {p.after} {happened}",
                    trace_id=ctx.trace_id,
                    span_id=waits[0].span_id,
                )
            running = any(b.start and b.start < after.start for b in own)
            why = f"still running when {p.after} started" if running else "not before it"
            return self.fail(
                f"{p.after} {happened} without a completed prior {p.before}{of} ({p.before} {why})"
                f"{_meant(ctx, p.before)}",
                **where,
            )
        if all(b.span_id in ctx.accepted for b in ended):
            return self.inconclusive(
                f"the answer to {p.before} did not show that the work was done: whether it was before "
                f"{p.after} is not known",
                trace_id=ctx.trace_id,
                span_id=ended[0].span_id,
            )
        if not p.only_if:
            return None
        last = _standing(ended)
        return self._allowed(ctx, p, last, [befores.said(b) for b in last], after, f"{happened}{of}")

    def _allowed(
        self,
        ctx: EvaluationContext,
        p: OrderParams,
        last: list[Event],
        said: list[bool | None],
        after: Event,
        happened: str,
    ) -> EvaluationResult | None:
        """Whether the answers that stood when `after` started all say what `only_if` asks for."""
        if all(said):
            return None
        condition = p.only_if or {}
        wanted, no = (
            describe_filter(condition),
            [b for b, yes in zip(last, said, strict=True) if yes is False],
        )
        where = {"trace_id": ctx.trace_id, "span_id": after.span_id}
        if no and (p.same or len(no) == len(last)):
            return self.fail(
                f"{p.after} {happened}, and the last answer of {p.before} did not have {wanted}: "
                f"{_shown(no[0].span, condition)}",
                kind="against_the_answer",
                **where,
                answered_in=no[0].span_id,
            )
        if no:
            return self.inconclusive(
                f"{p.after} {happened}, and {p.before} gave {len(last)} answers at the same time, not all "
                f"with {wanted}: `same` can name the field that says which one belongs to it",
                **where,
            )
        blank = last[said.index(None)]
        return self.inconclusive(
            f"{p.after} {happened}, and the last answer of {p.before} does not tell whether {wanted}: "
            f"{_shown(blank.span, condition)}",
            **where,
            answered_in=blank.span_id,
        )


_LONG_AGO = datetime.min.replace(tzinfo=UTC)


def _standing(ended: list[Event]) -> list[Event]:
    """The answers that no later one replaced. One replaces another when it was asked for after that was
    given; of two reviewers at the same time neither replaces the other."""
    last = max(ended, key=lambda e: (e.start, e.done))
    return [
        e
        for e in ended
        if not (last.start and e.done and last.start >= e.done)
        or (e.start, e.done) == (last.start, last.done)
    ]


def _shown(span: dict[str, Any], condition: dict[str, Any]) -> str:
    """What the answer has instead, in a few words."""
    answers = _answers(span)
    fields = list(dict.fromkeys(key.partition("__")[0] for key in condition))
    for answer in filter(None, (_fields(a, condition) for a in answers)):
        has = {f: templating.lookup(answer, f, None) for f in fields}
        if any(v is not None for v in has.values()):
            return ", ".join(f"no {f}" if v is None else f"{f} is {v!r:.80}" for f, v in has.items())
    if not answers:
        return "it was not recorded"
    if isinstance(answers[0], dict):
        return f"it has {', '.join(sorted(map(str, answers[0]))[:10]) or 'nothing'}"
    return f"it has no fields, only {str(answers[0])[:80]!r} (a whole answer is asked for as `{WHOLE}`)"


class TrajectoryParams(Params):
    # not `required`: every assertion has its own `required: bool` (does it gate the verdict?)
    required_steps: list[EventName] = Field(default_factory=list)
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
    # 1.5.0: `ordering` as in `tool_order` 3.0.0
    # 1.6.0: `step:` for a step the conventions name
    version = "1.6.0"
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
    event: EventName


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
    name, a step of a graph (`node:review`) or of the agent (`step:search_memory`)."""

    name = "required_event"
    # 1.1.0: nothing recorded gives no verdict
    # 1.2.0: `node:` for a step of a graph, `min` and `max`
    # 1.3.0: `step:` for a step the conventions name
    version = "1.3.0"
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
                f"{p.event} {_WAITS}", trace_id=ctx.trace_id, span_id=waits[0].span_id, count=n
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
                span_id=pos[p.max].span_id,
                count=n,
            )
        where = {"span_id": pos[0].span_id} if pos else {}
        times = f" {n} time(s)" if p.max is not None or p.min > 1 else ""
        return self.ok(f"event {p.event} observed{times}", count=n, **where)


class ForbiddenEvent(_Traj):
    """An event never happened: no completed tool call, span marked with that event name, step of a
    graph (`node:refund`) or of the agent (`step:create_memory`)."""

    name = "forbidden_event"
    # 1.1.0: nothing recorded gives no verdict
    # 1.2.0: `node:` for a step of a graph
    # 1.3.0: a call that was sent and whose end is not known gives no verdict
    # 1.4.0: `step:` for a step the conventions name
    version = "1.4.0"
    Params = EventParams

    def on_partial(self, ctx: EvaluationContext, p: EventParams, r: EvaluationResult) -> bool:
        return r.status == "FAIL"

    def evaluate(self, ctx: EvaluationContext, p: EventParams) -> EvaluationResult:
        pos = _events(ctx, p.event)
        if pos:
            return self.fail(
                f"forbidden event {p.event} observed", span_id=pos[0].span_id, trace_id=ctx.trace_id
            )
        maybe, why = _perhaps(ctx, p.event)
        if maybe:
            return self.inconclusive(f"{p.event} {why}", span_id=maybe[0].span_id, trace_id=ctx.trace_id)
        return self.ok(f"event {p.event} not observed{_meant(ctx, p.event)}")
