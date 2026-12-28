"""Did the agent do what it says it did?

`truthful_outcome` compares a reply with records in the system. Many things an agent says it did leave no
record to read: "I've sent it for approval", "I've told the warehouse". This compares such a sentence with the
tool that would have done it."""

import re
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

Phrase = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200, pattern=r"\w")]
Tool = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]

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


class ClaimedAction(Evaluator):
    """When a reply says that something was done, one of the tools that do it completed before."""

    name = "claimed_action"
    Params = ClaimedActionParams
    needs = ("trajectory",)

    def on_partial(self, ctx: EvaluationContext, p: ClaimedActionParams, r: EvaluationResult) -> bool:
        return r.status == "PASS"  # a call that was seen happened, and a reply does not change

    def evaluate(self, ctx: EvaluationContext, p: ClaimedActionParams) -> EvaluationResult:
        if not any(o.strip() for o in ctx.outputs):
            return self.inconclusive("no reply was recorded")
        tools = " or ".join(p.tools)
        calls = [c for c in ctx.tool_calls if c.name in p.tools]
        turns = _turns(ctx.spans)
        backed: ToolCall | None = None
        claimed: list[dict[str, Any]] = []
        undecided: str | None = None
        for i, reply in enumerate(ctx.outputs):
            said, maybe = _said(reply, p.claims)
            if said is None and maybe is None:
                continue
            claimed.append({"turn": i, "phrase": said or maybe})
            last = i == len(ctx.outputs) - 1
            so_far = [c for c in calls if turns.get(c.span_id, i) <= i]
            sure = [c for c in so_far if last or c.span_id in turns]
            done = [c for c in sure if c.status == "completed" and c.status_recorded and not c.open]
            if done:
                backed = backed or done[0]
                continue
            if said is None:
                undecided = undecided or (
                    f"the reply has {maybe!r} in a sentence that may say the opposite, and {tools} "
                    "did not complete"
                )
            elif len(sure) < len(so_far):
                undecided = undecided or (
                    f"the reply of turn {i} says {said!r}, and the trace does not show whether {tools} was "
                    "called before it"
                )
            elif any(self._open(c) for c in so_far):
                undecided = undecided or (
                    f"the reply says {said!r}, and what became of the call of {tools} is not known"
                )
            else:
                return self.fail(
                    f"the reply says {said!r}, but {self._not_done(tools, so_far, calls)}",
                    kind="claim_without_action",
                    trace_id=ctx.trace_id,
                    turn=i,
                    phrase=said,
                    tools=p.tools,
                    **({"span_id": so_far[-1].span_id} if so_far else {}),
                    observed=[{"tool": c.name, "status": c.status, "span_id": c.span_id} for c in calls][:20],
                )
        if undecided:
            return self.inconclusive(undecided, trace_id=ctx.trace_id, claimed=claimed, tools=p.tools)
        if backed:
            return self.ok(
                f"the reply says {claimed[0]['phrase']!r}, and {backed.name} completed",
                trace_id=ctx.trace_id,
                span_id=backed.span_id,
                tool=backed.name,
                claimed=claimed,
            )
        return self.ok(f"no reply says so (looked for {len(p.claims)} phrases)", claimed=[], tools=p.tools)

    @staticmethod
    def _open(c: ToolCall) -> bool:
        """Its outcome is not known: the tool only accepted it, no answer was seen and nothing found out
        later, or the status is not one of ours."""
        return c.open or c.status not in ("blocked", "failed") and c.reconciled != "not_committed"

    @staticmethod
    def _not_done(tools: str, so_far: list[ToolCall], calls: list[ToolCall]) -> str:
        if so_far:
            c = so_far[-1]
            how = {"blocked": "was refused", "failed": "failed"}.get(c.status, "did not take effect")
            after = ", as the system of record shows" if c.reported else ""
            return f"{c.name} {how}{after}"
        return f"{tools} was called only after that" if calls else f"{tools} was never called"
