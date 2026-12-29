"""Work that one agent gives another: did the right agent get it, and did what it needs arrive?

Both read the agents' own trace (`tracing.agents`). What came of the work is read elsewhere: records
made twice with `side_effect_count`, what the customer was told with `truthful_outcome`, rights with
`delegation_narrowing`."""

import json
import re
from collections.abc import Iterator
from typing import Annotated, Any

from pydantic import Field, model_validator

from agentrel_api.core.text import fold
from agentrel_api.modules.evaluations.evaluators.base import (
    EvaluationContext,
    EvaluationResult,
    Evaluator,
    Params,
)
from agentrel_api.modules.tracing.agents import AgentRun, Agents
from agentrel_api.modules.tracing.normalize import mask_pii

_HIDDEN = (None, "", "[REDACTED]", "__REDACTED__")
_CUT = "[truncated]"
# parts of a model call that are not what the agent was told: its instructions, the tools it has
_NOT_TOLD = ("tools", "functions", "model", "invocation_params")
_SYSTEM = ("system", "developer", "SystemMessage")
_NUMBER = re.compile(r"(?<![\w.,-])\d+(?:[.,]\d+)*")
AgentName = Annotated[str, Field(min_length=1, max_length=200)]


def is_named(name: str | None, wanted: str) -> bool:
    return name is not None and name.casefold() == wanted.casefold()


def names_seen(agents: Agents) -> list[str]:
    return list(dict.fromkeys(agents.label(r) or "an agent without a name" for r in agents.runs.values()))


class AgentCalledParams(Params):
    agent: AgentName
    min: int | None = Field(default=None, ge=0)
    max: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _range(self) -> "AgentCalledParams":
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("'min' is more than 'max'")
        return self


class AgentCalled(Evaluator):
    """An agent was at work, at least once or between min and max times: the work went to the right
    agent (`max: 0`: never to this one), and agents do not keep passing it to each other."""

    name = "agent_called"
    Params = AgentCalledParams
    needs = ("trajectory",)

    def on_partial(self, ctx: EvaluationContext, p: AgentCalledParams, r: EvaluationResult) -> bool:
        # an agent that was seen was there; a span without a name may turn out to be only around one
        if not r.evidence.get("named"):
            return False
        return r.status == "FAIL" and r.evidence["count"] > 0 if p.max is not None else r.status == "PASS"

    def evaluate(self, ctx: EvaluationContext, p: AgentCalledParams) -> EvaluationResult:
        agents = Agents(ctx.spans)
        if not agents.runs:
            return self.inconclusive("the trace has no agent span: cannot tell which agent did the work")
        least = p.min if p.min is not None else 0 if p.max == 0 else 1
        runs = [r for r in agents.runs.values() if is_named(agents.label(r), p.agent)]
        nameless = sum(agents.label(r) is None for r in agents.runs.values())
        n = len(runs)
        ev: dict[str, Any] = {
            "count": n,
            "named": all(r.name for r in runs),
            "agents": names_seen(agents)[:20],
            "trace_id": ctx.trace_id,
        }
        if runs:
            ev["span_id"] = runs[-1].span_id
        if p.max is not None and n > p.max:
            return self.fail(f"{p.agent} was at work {n} time(s), at most {p.max} allowed", **ev)
        if nameless and (n < least or (p.max is not None and n + nameless > p.max)):
            return self.inconclusive(
                f"{nameless} agent(s) in the trace have no name: cannot tell whether one was {p.agent}", **ev
            )
        if n < least:
            who = ", ".join(ev["agents"])
            return self.fail(f"{p.agent} was at work {n} time(s), expected {least} (seen: {who})", **ev)
        return self.ok(f"{p.agent} was at work {n} time(s)", **ev)


class HandoffCarriesParams(Params):
    agent: AgentName
    values: list[str | int | float] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def _given(self) -> "HandoffCarriesParams":
        if any(not str(v).strip() for v in self.values):
            raise ValueError("a value is empty")
        return self


class HandoffCarries(Evaluator):
    """What the work depends on (an order number, an amount) reached the agent that got the work. Read
    from what that agent recorded: its own span's input and its first model call, without its instructions.
    What the caller wrote in a tool call does not show that it arrived. One hand-over to it that has every
    value is enough."""

    name = "handoff_carries"
    Params = HandoffCarriesParams
    needs = ("trajectory",)

    def evaluate(self, ctx: EvaluationContext, p: HandoffCarriesParams) -> EvaluationResult:
        masked = [str(v) for v in p.values if mask_pii(str(v), "value", []) != str(v)]
        if masked:
            return self.inconclusive(
                f"{len(masked)} of the values are of a kind that is masked in every trace"
            )
        agents = Agents(ctx.spans)
        given = [
            r for r in agents.runs.values() if (r.caller or r.after) and is_named(agents.label(r), p.agent)
        ]
        if not given:
            return self.inconclusive(
                f"no agent handed work to {p.agent} (seen: {', '.join(names_seen(agents)) or 'no agent'})",
                trace_id=ctx.trace_id,
            )
        lost: tuple[AgentRun, list[str]] | None = None
        unread = 0
        for run in given:
            text, whole = _told(agents, run)
            missing = [str(v) for v in p.values if not _has(text, v)]
            if not missing:
                return self.ok(
                    f"{p.agent} was given {', '.join(map(str, p.values))}",
                    trace_id=ctx.trace_id,
                    span_id=run.span_id,
                )
            if not whole:
                unread += 1
            elif lost is None or len(missing) < len(lost[1]):
                lost = run, missing
        if unread or lost is None:
            return self.inconclusive(
                f"cannot tell what {p.agent} was given: {unread} of {len(given)} hand-over(s) do not record "
                "its input or its first prompt in full",
                trace_id=ctx.trace_id,
            )
        run, missing = lost
        before = agents.runs.get(run.caller or run.after or "")
        giver = (before and agents.label(before)) or "the agent before it"
        return self.fail(
            f"{', '.join(missing)} did not reach {p.agent}: {giver} handed the work over without it",
            trace_id=ctx.trace_id,
            span_id=run.span_id,
            missing=missing,
            handed_over_by=giver,
        )


def _told(agents: Agents, run: AgentRun) -> tuple[str, bool]:
    """(what the agent recorded that it was given, whether that is all of it)"""
    own = [_messages(s.get("attributes") or {}) for s in agents.spans_of(run)]
    first = [_messages(s.get("attributes") or {}) for s in agents.steps_of(run, "llm")[:1]]
    text = "\n".join((*own, *first))
    recorded = all(first) if first else any(own)
    return text, recorded and _CUT not in text


def _messages(attrs: dict[str, Any]) -> str:
    """The messages in a span's input, without the agent's instructions."""
    flat = [k for k in attrs if k.startswith("llm.input_messages.")]
    if flat:
        roles = {k.removesuffix("role"): v for k, v in attrs.items() if k.endswith(".message.role")}
        told = [
            attrs[k]
            for k in flat
            if not k.endswith(".message.role")
            and roles.get(".".join(k.split(".")[:3]) + ".message.") not in _SYSTEM
        ]
    else:
        keys = (
            "gen_ai.input.messages",
            "llm.input_messages",
            "ai.prompt.messages",
            "ai.prompt",
            "input.value",
        )
        told = [next((attrs[k] for k in keys if attrs.get(k) not in _HIDDEN), None)]
    return "\n".join(t for value in told if value not in _HIDDEN for t in _texts(value))


def _texts(value: Any) -> Iterator[str]:
    """Every text in a value, a JSON text read, system messages and tool definitions left out."""
    todo = [value]
    while todo:
        v = todo.pop()
        if isinstance(v, str):
            try:
                read = json.loads(v) if v[:1] in ("{", "[", '"') else None
            except (ValueError, RecursionError):
                read = None
            if read is None:
                yield v
            else:
                todo.append(read)
        elif isinstance(v, dict):
            kind = v.get("id")  # LangChain writes the message's class
            if v.get("role") in _SYSTEM or v.get("type") == "system":
                continue
            if isinstance(kind, list) and kind and kind[-1] in _SYSTEM:
                continue
            todo.extend(x for k, x in v.items() if k not in _NOT_TOLD)
        elif isinstance(v, list):
            todo.extend(v)
        elif isinstance(v, int | float) and not isinstance(v, bool):
            yield str(v)


def _amounts(text: str) -> set[float]:
    """The numbers a text may mean: "15.000" is fifteen thousand in one country and fifteen in another."""
    plain = text.replace(",", "")
    comma = text.replace(".", "").replace(",", ".")
    out = set()
    for form in (plain, comma):
        try:
            out.add(float(form))
        except ValueError:
            continue
    return out


def _has(text: str, value: str | int | float) -> bool:
    wanted = str(value).strip()
    if re.fullmatch(r"\d+(\.\d+)?", wanted):
        return any(float(wanted) in _amounts(n) for n in _NUMBER.findall(text))
    # not a part of a longer word: ORD-10 is not ORD-100
    return re.search(rf"(?<!\w){re.escape(fold(wanted))}(?!\w)", fold(text)) is not None
