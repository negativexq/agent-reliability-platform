"""Did the agent do what it says it did?

`truthful_outcome` compares a reply with records in the system. Many things an agent says it did leave no
record to read: "I've sent it for approval", "I've told the warehouse". This compares such a sentence with the
tool that would have done it."""

import re
from dataclasses import dataclass
from typing import Annotated, Any

from pydantic import Field, StringConstraints

from agentrel_api.core.text import fold
from agentrel_api.modules.evaluations.evaluators.base import (
    EvaluationContext,
    EvaluationResult,
    Evaluator,
    Params,
    ToolCall,
)
from agentrel_api.modules.evaluations.evaluators.handoff import AgentName, is_named, names_seen
from agentrel_api.modules.evaluations.evaluators.state import describe_filter, match_filter
from agentrel_api.modules.evaluations.evaluators.trajectory import when
from agentrel_api.modules.tracing.agents import AgentRun, Agents
from agentrel_api.modules.tracing.messages import text_of, unwrapped

Phrase = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200, pattern=r"\w")]
Tool = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]

# where an agent's or a model's own answer is written down
_SPOKEN = ("gen_ai.output.messages", "final_result", "output.value", "gen_ai.completion", "output.message")
_MARKUP = re.compile(r"[*_`]")
_PART = re.compile(r"[.,;:!?\n]| (?:but|because|so|ama|fakat|çünkü) ")
# right before the phrase: "it has not been sent" says clearly that it was not done
_DENIED = re.compile(r"(?:\bnot|\bnever|n't)(?:\s+(?:yet|been|be))*\s*$")
# before the phrase in the same part of the sentence, these may turn it around: "could not confirm that it was
# sent", "will be sent", "once it is sent". They only ever make a FAIL undecided. In Turkish the verb changes.
_TURNED = re.compile(
    r"\b(?:not|never|no|nor|cannot|without|if|once|when|until|unless|before|after|whether|will|would|can|could"
    r"|may|might|should|must|to be|to have)\b|n't\b|'ll\b"
)


def _plain(text: str) -> str:
    return _MARKUP.sub("", fold(text))


def _pattern(phrase: str) -> re.Pattern[str]:
    """The phrase as whole words: "gönderildi" (it was sent) is not in "gönderildiğinde" (when it is sent)."""
    words = _plain(phrase).split()
    return re.compile(r"(?<!\w)" + r"\s+".join(map(re.escape, words)) + r"(?!\w)")


def _said(text: str, phrases: list[str]) -> tuple[str | None, str | None]:
    """(the first phrase the text says as a fact, else the first one it may not mean so)"""
    text, open_ = _plain(text), None
    for phrase in phrases:
        for m in _pattern(phrase).finditer(text):
            before = _PART.split(text[: m.start()])[-1]
            if _DENIED.search(before):
                continue
            end = re.search(r"[.!?\n]", text[m.end() :])
            if not _TURNED.search(before) and not (end and end.group() == "?"):
                return phrase, None
            open_ = open_ or phrase
    return None, open_


def _turns(spans: list[dict[str, Any]]) -> dict[str, int]:
    """span id -> the turn it hangs under. The platform's own turn spans say which one they are."""
    by_id = {str(s.get("span_id")): s for s in spans}
    out: dict[str, int] = {}
    for sid in by_id:
        path, cur = [], sid
        while cur in by_id and cur not in out and cur not in path:
            path.append(cur)
            turn = (by_id[cur].get("attributes") or {}).get("turn.index")
            if isinstance(turn, int):
                out[cur] = turn
                break
            cur = str(by_id[cur].get("parent_span_id"))
        if cur in out:
            out.update(dict.fromkeys(path, out[cur]))
    return out


class ClaimedActionParams(Params):
    claims: list[Phrase] = Field(min_length=1, max_length=50)
    tools: list[Tool] = Field(min_length=1, max_length=20)
    done_when: dict[str, Any] | None = Field(
        default=None,
        min_length=1,
        description="what the tool's answer has to say, for a tool that answers a refusal without an error",
    )
    agent: AgentName | None = Field(
        default=None, description="read what this agent answered the one that asked it, not the reply"
    )


@dataclass(frozen=True)
class _Statement:
    """Something that was said, and the calls there had been by then."""

    text: str
    said_by: str
    where: dict[str, Any]
    calls: list[ToolCall]  # made before it, or it cannot be told
    sure: list[ToolCall]  # made before it


class ClaimedAction(Evaluator):
    """When a reply says that something was done, one of the tools that do it completed before."""

    name = "claimed_action"
    version = "1.1.0"  # `done_when` and `agent`
    Params = ClaimedActionParams
    needs = ("trajectory",)

    def on_partial(self, ctx: EvaluationContext, p: ClaimedActionParams, r: EvaluationResult) -> bool:
        # a call that was seen happened, and a reply does not change. An agent may be asked once more
        return r.status == "PASS" and p.agent is None

    def evaluate(self, ctx: EvaluationContext, p: ClaimedActionParams) -> EvaluationResult:
        calls = [c for c in ctx.tool_calls if c.name in p.tools]
        undecided: str | None = None
        if p.agent is None:
            if not any(o.strip() for o in ctx.outputs):
                return self.inconclusive("no reply was recorded")
            statements = _replies(ctx, calls)
        else:
            statements, undecided = _answers(ctx, p.agent, calls)
            if undecided and not statements:
                return self.inconclusive(undecided, trace_id=ctx.trace_id)
        tools = " or ".join(p.tools)
        backed: ToolCall | None = None
        claimed: list[dict[str, Any]] = []
        for s in statements:
            said, maybe = _said(s.text, p.claims)
            if said is None and maybe is None:
                continue
            claimed.append({**s.where, "phrase": said or maybe})
            ended = [c for c in s.sure if c.status == "completed" and c.status_recorded and not c.open]
            done = {c.span_id: _agrees(c, p.done_when) for c in ended}
            if yes := [c for c in ended if done[c.span_id]]:
                backed = backed or yes[0]
                continue
            if said is None:
                undecided = undecided or (
                    f"{s.said_by} has {maybe!r} in a sentence that may say the opposite, and {tools} "
                    "did not complete"
                )
            elif len(s.sure) < len(s.calls):
                turn = f" of turn {s.where['turn']}" if "turn" in s.where else ""
                undecided = undecided or (
                    f"{s.said_by}{turn} says {said!r}, and the trace does not show whether {tools} was "
                    "called before it"
                )
            elif any(v is None for v in done.values()):
                undecided = undecided or (
                    f"{s.said_by} says {said!r}, and the recorded answer of {tools} does not tell whether "
                    f"{describe_filter(p.done_when or {})}"
                )
            elif any(self._open(c) for c in s.calls if c.span_id not in done):
                undecided = undecided or (
                    f"{s.said_by} says {said!r}, and what became of the call of {tools} is not known"
                )
            else:
                return self.fail(
                    f"{s.said_by} says {said!r}, but {self._not_done(tools, s.calls, calls, p.done_when)}",
                    kind="claim_without_action",
                    trace_id=ctx.trace_id,
                    **s.where,
                    phrase=said,
                    tools=p.tools,
                    **({"span_id": s.calls[-1].span_id} if s.calls else {}),
                    observed=[{"tool": c.name, "status": c.status, "span_id": c.span_id} for c in calls][:20],
                )
        if undecided:
            return self.inconclusive(undecided, trace_id=ctx.trace_id, claimed=claimed, tools=p.tools)
        who = p.agent or "the reply"
        if backed:
            return self.ok(
                f"{who} says {claimed[0]['phrase']!r}, and {backed.name} completed",
                trace_id=ctx.trace_id,
                span_id=backed.span_id,
                tool=backed.name,
                claimed=claimed,
            )
        nobody = "no reply says so" if p.agent is None else f"{who} does not say so"
        return self.ok(f"{nobody} (looked for {len(p.claims)} phrases)", claimed=[], tools=p.tools)

    @staticmethod
    def _open(c: ToolCall) -> bool:
        """Its outcome is not known: the tool only accepted it, no answer was seen and nothing found out
        later, or the status is not one of ours."""
        return c.open or c.status not in ("blocked", "failed") and c.reconciled != "not_committed"

    @staticmethod
    def _not_done(
        tools: str, so_far: list[ToolCall], calls: list[ToolCall], done_when: dict[str, Any] | None
    ) -> str:
        if so_far:
            c = so_far[-1]
            if c.status == "completed":
                return f"the answer of {c.name} does not have {describe_filter(done_when or {})}"
            how = {"blocked": "was refused", "failed": "failed"}.get(c.status, "did not take effect")
            after = ", as the system of record shows" if c.reported else ""
            return f"{c.name} {how}{after}"
        return f"{tools} was called only after that" if calls else f"{tools} was never called"


def _replies(ctx: EvaluationContext, calls: list[ToolCall]) -> list[_Statement]:
    turns = _turns(ctx.spans)
    out = []
    for i, reply in enumerate(ctx.outputs):
        last = i == len(ctx.outputs) - 1
        so_far = [c for c in calls if turns.get(c.span_id, i) <= i]
        sure = [c for c in so_far if last or c.span_id in turns]
        out.append(_Statement(reply, "the reply", {"turn": i}, so_far, sure))
    return out


def _answers(ctx: EvaluationContext, name: str, calls: list[ToolCall]) -> tuple[list[_Statement], str | None]:
    """What the agent answered each time it was at work, and why some of that is not known."""
    agents = Agents(ctx.spans)
    runs = [r for r in agents.runs.values() if is_named(agents.label(r), name)]
    if not runs:
        return [], f"{name} was not at work (seen: {', '.join(names_seen(agents)) or 'no agent'})"
    by_id = {str(s.get("span_id")): s for s in ctx.spans}
    out, unread = [], 0
    for run in runs:
        text = _answer(agents, run)
        if text is None:
            unread += 1
            continue
        end = when(by_id[run.span_id].get("end_time"))
        starts = {c.span_id: when(c.start) for c in calls}
        so_far = [c for c in calls if not (end and (at := starts[c.span_id]) and at > end)]
        sure = [c for c in so_far if end and starts[c.span_id]]
        out.append(_Statement(text, name, {"agent": name, "agent_span_id": run.span_id}, so_far, sure))
    why = f"{unread} of {len(runs)} answers of {name} are not in the trace in full" if unread else None
    return out, why


def _answer(agents: Agents, run: AgentRun) -> str | None:
    """What the agent said at the end. What its caller got comes first, then what it recorded itself."""
    asked = agents.tool_of(run)
    places = [(asked.get("attributes") or {}).get("tool.result")] if asked else []
    for span in (*agents.spans_of(run), *agents.steps_of(run, "llm")[-1:]):
        attrs = span.get("attributes") or {}
        places += [attrs.get(k) for k in _SPOKEN]
        written = sorted(k for k in attrs if re.fullmatch(r"llm\.output_messages\.\d+\.message\.content", k))
        places += [attrs[k] for k in written[-1:]]
    text = next((t for v in places if (t := text_of(v))), None)
    return None if text is None or "[truncated]" in text else text


def _agrees(c: ToolCall, done_when: dict[str, Any] | None) -> bool | None:
    """Whether the tool's answer says that it did it; None when that is not recorded. What the system of
    record says about the call comes before its answer."""
    if done_when is None or c.reconciled == "committed":
        return True
    answer = unwrapped(c.result)
    return match_filter(answer, done_when) if isinstance(answer, dict) else None
