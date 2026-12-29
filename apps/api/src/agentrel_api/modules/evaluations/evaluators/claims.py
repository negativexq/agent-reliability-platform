"""Did the agent do what it says it did?

`truthful_outcome` compares a reply with records in the system. Many things an agent says it did leave no
record to read: "I've sent it for approval", "I've told the warehouse". This compares such a sentence with the
tool that would have done it."""

import json
import re
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass
from typing import Annotated, Any, NamedTuple, Self

from pydantic import Field, StringConstraints, model_validator

from agentrel_api.core import templating
from agentrel_api.core.text import fold
from agentrel_api.modules.evaluations.evaluators.base import (
    EvaluationContext,
    EvaluationResult,
    Evaluator,
    Params,
    ToolCall,
)
from agentrel_api.modules.evaluations.evaluators.handoff import AgentName, is_named, names_seen
from agentrel_api.modules.evaluations.evaluators.state import describe_filter, is_null, match_filter
from agentrel_api.modules.evaluations.evaluators.trajectory import when
from agentrel_api.modules.tracing.agents import AgentRun, Agents
from agentrel_api.modules.tracing.messages import HIDDEN, text_of, unwrapped

Phrase = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200, pattern=r"\w")]
Tool = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]

# where an agent's or a model's own answer is written down
_SPOKEN = ("gen_ai.output.messages", "final_result", "output.value", "gen_ai.completion", "output.message")
_MARKUP = re.compile(r"[*_`]")
# where one statement ends and the next begins
_PART = re.compile(r"[.,;:!?\n\u2013\u2014]| (?:but|because|so|ama|fakat|çünkü) ")
# the same before a name: a comma stands between names too ("none of A, B and C"), so it ends nothing there
_BEFORE_NAMES = re.compile(r"[;:!?\n\u2013\u2014]|\.(?=\s)| (?:but|because|so|ama|fakat|çünkü) ")
_SENTENCE = re.compile(r"[.!?](?=\s|$)|\n")
_STOP = re.compile(r"[.!?\n]")
_WORD = re.compile(r"\w")
_BULLET = r"(?:[-\u2022]\s+|\d+[.)]\s+)?+"


def _plain(text: str) -> str:
    return _MARKUP.sub("", fold(text))


def _pattern(phrase: str) -> re.Pattern[str]:
    """The phrase as whole words: "gönderildi" (it was sent) is not in "gönderildiğinde" (when it is sent)."""
    words = _plain(phrase).split()
    return re.compile(r"(?<!\w)" + r"\s+".join(map(re.escape, words)) + r"(?!\w)")


class _Text:
    """A reply, and where its parts begin and end. Found once: a reply can be long, and
    a phrase stand in it often."""

    def __init__(self, text: str) -> None:
        self.text = _plain(text)
        self._begin = {p: [m.end() for m in p.finditer(self.text)] for p in (_PART, _BEFORE_NAMES, _SENTENCE)}
        self._ends = [m.start() for m in _SENTENCE.finditer(self.text)]
        self._stops = [m.start() for m in _STOP.finditer(self.text)]

    def _from(self, at: int, parts: re.Pattern[str]) -> int:
        begin = self._begin[parts]
        i = bisect_right(begin, at)
        return begin[i - 1] if i else 0

    def states(self, m: re.Match[str], parts: re.Pattern[str]) -> bool:
        """Whether a statement begins with the match, and is no question."""
        if _WORD.search(self.text, self._from(m.start(), parts), m.start()):
            return False
        i = bisect_left(self._stops, m.end())
        return i == len(self._stops) or self.text[self._stops[i]] != "?"

    def sentence(self, m: re.Match[str]) -> tuple[int, int]:
        i = bisect_left(self._ends, m.end())
        return self._from(m.start(), _SENTENCE), self._ends[i] if i < len(self._ends) else len(self.text)


def _said(text: str, phrases: list[str]) -> tuple[str | None, str | None]:
    """(the first phrase the text states, else the first one it only contains)

    A phrase is a statement where a statement begins with it: "I've refunded it", "Done, I've refunded it".
    What stands before it can turn it around ("nothing has been refunded", "once I've refunded it"), in more
    ways than a list can name, so then nobody is called a liar."""
    read, contained = _Text(text), None
    for phrase in phrases:
        for m in _pattern(phrase).finditer(read.text):
            if read.states(m, _PART):
                return phrase, None
            contained = contained or phrase
    return None, contained


class _Claim(NamedTuple):
    one: str | None  # which of `each` it is about; None without `each`
    phrase: str
    sure: bool


class _Names:
    """The things a reply can say it of, one by one. `{order_id}` in a phrase is where their names stand:
    one, or several with commas between them. A word between two names ("and") belongs in the phrase,
    because "A, not B" has the same form."""

    def __init__(self, each: list[str], field: str) -> None:
        self._by = {_plain(v): v for v in each}
        self.all = list(self._by.values())
        self.field, self.place = field, f"{{{field}}}"
        longest = sorted(self._by, key=len, reverse=True)
        # as a whole: ORD-1 is not in ORD-12, in ORD-1-B or in 1.ORD-1
        self._one = rf"(?<!\w)(?<!\w[-.])(?<!\d,)(?:{'|'.join(map(re.escape, longest))})(?!\w|[-.]\w|,\d)"
        self._name = re.compile(self._one)
        self._phrases: dict[str, re.Pattern[str]] = {}
        self._calls: dict[str, tuple[set[str], bool, set[str]]] = {}
        self._parts: dict[str, dict[str, list[dict[str, Any]]]] = {}

    def read(self, text: str, start: int = 0, stop: int | None = None) -> list[str]:
        found = self._name.finditer(text, start, len(text) if stop is None else stop)
        return list(dict.fromkeys(self._by[m.group()] for m in found))

    def _last(self, phrase: str) -> bool:
        return phrase.strip().rstrip(",").endswith(self.place)

    def _pattern(self, phrase: str) -> re.Pattern[str]:
        """The phrase, with the names where it has `{order_id}`. A list, one name on a line, only at its end:
        in front of a word the name on the line before belongs to something else.

        What names were read is not read again another way (`+`), and no more of them than there are."""
        if phrase not in self._phrases:
            more = f"{{0,{len(self.all)}}}+,?+"
            row = rf"{_BULLET}{self._one}(?:\s*,\s*{self._one}){more}"
            end = rf"{_BULLET}{self._one}(?:[^\S\n]*(?:,\s*|\n[^\S\n]*){_BULLET}{self._one}){more}"
            place = re.escape(self.place)
            # one place takes several names and the comma after them
            words = re.sub(rf"{place}(?:\s*,\s*{place})*(?:\s*,)?", lambda _: self.place, phrase).split()
            split = [[re.escape(_plain(part)) for part in w.split(self.place)] for w in words]
            last = len(split) - 1 if self._last(phrase) else -1
            parts = [(end if i == last else row).join(w) for i, w in enumerate(split)]
            self._phrases[phrase] = re.compile(r"(?<!\w)" + r"\s+".join(parts) + r"(?!\w)")
        return self._phrases[phrase]

    def claims(self, reply: str, phrases: list[str]) -> list[_Claim]:
        """Of which ones the reply states it, and of which it may.

        A phrase with names states it of those names, a phrase without names of every one. Not when the
        reply does name some: "I've refunded it" is then about one of them, and nothing says which."""
        read = _Text(reply)
        text = read.text
        stated: list[tuple[int, int]] = []
        unsure: list[tuple[int, int, str, tuple[int, int]]] = []
        sure: dict[str, str] = {}
        maybe: dict[str, str] = {}
        after: dict[int, tuple[int, str]] = {}  # where a part ends -> from where in it more names are read
        names_some = bool(self._name.search(text))
        for phrase in phrases:
            named = self.place in phrase
            for m in self._pattern(phrase).finditer(text):
                if not (read.states(m, _BEFORE_NAMES if named else _PART) and (named or not names_some)):
                    unsure.append((*m.span(), phrase, read.sentence(m)))
                    continue
                stated.append(m.span())
                ones = self.read(m.group()) if named else self.all
                if named and self._last(phrase):
                    # More names can follow in a way the phrase does not have, "A (the lamp) and B", and the
                    # last one can begin something new: "A, B is late"
                    if len(ones) > 1 and re.compile(r"[^\S\n]*\w").match(text, m.end()):
                        maybe.setdefault(ones.pop(), phrase)
                    ends = re.compile(r"\n\s*\n") if "\n" in m.group() else _BEFORE_NAMES
                    end = ends.search(text, m.end())
                    after.setdefault(end.start() if end else len(text), (m.end(), phrase))
                for v in ones:
                    sure.setdefault(v, phrase)
        for stop, (start, phrase) in after.items():
            for v in self.read(text, start, stop):
                maybe.setdefault(v, phrase)
        stated.sort()
        reach = [stated[0][1]] if stated else []  # how far those reach that begin here or before
        for _, b in stated[1:]:
            reach.append(max(reach[-1], b))
        seen: dict[tuple[int, int], str] = {}
        for start, stop, phrase, sentence in unsure:
            i = bisect_right(stated, (start, len(text)))
            if not i or reach[i - 1] < stop:  # else the longer phrase has said of which ones
                seen.setdefault(sentence, phrase)
        for sentence, phrase in seen.items():
            for v in self.read(text, *sentence) or self.all:
                maybe.setdefault(v, phrase)
        return [_Claim(v, sure.get(v) or maybe[v], v in sure) for v in self.all if v in sure or v in maybe]

    def calls(self, calls: list[ToolCall]) -> tuple[dict[str, list[ToolCall]], dict[str, list[ToolCall]]]:
        """(the calls for each one, those that may have been for it)"""
        mine: dict[str, list[ToolCall]] = defaultdict(list)
        maybe: dict[str, list[ToolCall]] = defaultdict(list)
        for c in calls:
            for_, hidden, in_text = self._for(c)
            for v in for_:
                mine[v].append(c)
            for v in self.all if hidden else in_text:
                if v not in for_:
                    maybe[v].append(c)
        return mine, maybe

    def _for(self, c: ToolCall) -> tuple[set[str], bool, set[str]]:
        """(the ones it was made for, whether the trace hides some, those in the middle of a text there:
        "ORD-1; ORD-2")"""
        if c.span_id not in self._calls:
            value = self._given(c)
            values = value if isinstance(value, list) else [value]
            hidden = any(is_null(v) or v in HIDDEN for v in values if isinstance(v, str | None))
            texts = {_plain(v if isinstance(v, str) else json.dumps(v, default=str)) for v in values}
            for_ = {self._by[x] for x in texts if x in self._by}
            in_text = {v for x in texts if x not in self._by for v in self.read(x)}
            self._calls[c.span_id] = for_, hidden, in_text
        return self._calls[c.span_id]

    def _given(self, c: ToolCall) -> Any:
        for data in (c.arguments, unwrapped(c.result)):
            value = templating.lookup(data, self.field, None) if isinstance(data, dict) else None
            if not (is_null(value) or (isinstance(value, str) and value in HIDDEN)):
                return value
        return None

    def agrees(self, c: ToolCall, one: str, done_when: dict[str, Any] | None) -> bool | None:
        """As `_agrees`. Of a call for several, what its answer says about this one."""
        given = self._given(c) if done_when is not None else None
        if done_when is None or not isinstance(given, list):
            return _agrees(c, done_when)
        if c.span_id not in self._parts:
            self._parts[c.span_id] = self._parts_of(unwrapped(c.result))
        if about := self._parts[c.span_id].get(one):
            met = [match_filter(part, done_when) for part in about]
            return False if False in met else None if None in met else True
        return _agrees(c, done_when) if len(given) == 1 else None

    def _parts_of(self, answer: Any) -> dict[str, list[dict[str, Any]]]:
        """The parts of an answer that are about one: `{"id": "ORD-1", ...}` or `"ORD-1": {...}`."""
        parts: dict[str, list[dict[str, Any]]] = defaultdict(list)
        todo = [answer]
        while todo:
            v = todo.pop()
            if isinstance(v, dict):
                named = {_plain(str(x)) for x in v.values() if isinstance(x, str | int)}
                for name in named & self._by.keys():
                    parts[self._by[name]].append(v)
                for k, x in v.items():
                    if isinstance(x, dict) and (name := _plain(str(k))) in self._by:
                        parts[self._by[name]].append(x)
            if isinstance(v, dict | list):
                todo.extend(
                    x for x in (v.values() if isinstance(v, dict) else v) if isinstance(x, dict | list)
                )
        return parts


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
    each: list[Tool] | None = Field(
        default=None,
        min_length=1,
        max_length=50,
        description="what was asked for, e.g. two order numbers: what is said of one is compared with the "
        "call for that one. `{order_id}` in a phrase is where their names stand",
    )
    same: str | None = Field(
        default=None,
        pattern=r"^\w+(\.\w+)*$",
        max_length=200,
        description="the field of the tool's arguments that holds what is in `each`, e.g. order_id",
    )

    @model_validator(mode="after")
    def _each_by_a_field(self) -> Self:
        if (self.each is None) != (self.same is None):
            raise ValueError("each and same belong together: each: [ORD-1, ORD-2] and same: order_id")
        if self.each:
            for phrase in self.claims:
                for name in re.findall(r"\{([^{}]*)\}", phrase):
                    if name != self.same:
                        raise ValueError(
                            f"{{{name}}} in {phrase!r} is not the field in same: {{{self.same}}}"
                        )
            if not all(re.search(r"\w", _plain(v)) for v in self.each):
                raise ValueError("each needs names with a letter or a digit")
        return self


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
    # 1.1.0 `done_when` and `agent`
    # 2.0.0 FAIL only when a statement begins with the phrase, and no more lists of words that turn it around
    # 2.1.0 `each` and `same`: said of two, done for one
    version = "2.1.0"
    Params = ClaimedActionParams
    needs = ("trajectory",)
    scenario_only = frozenset({"each", "same"})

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
        names = _Names(p.each, p.same) if p.each and p.same else None
        backed: ToolCall | None = None
        claimed: list[dict[str, Any]] = []
        for s in statements:
            wrong: list[tuple[_Claim, str]] = []
            claims = names.claims(s.text, p.claims) if names else _one_claim(s.text, p.claims)
            grouped = (
                [names.calls(cs) for cs in (s.calls, s.sure, calls)]
                if names and claims
                else [({"": cs}, {}) for cs in (s.calls, s.sure, calls)]
            )
            for claim in claims:
                claimed.append(
                    {**s.where, "phrase": claim.phrase, **({"each": claim.one} if claim.one else {})}
                )
                done, unclear, why = self._backing(s, grouped, p, names, claim)
                backed = backed or done
                if done:
                    continue
                of = f" of {claim.one}" if claim.one else ""
                if not claim.sure:
                    hint = (
                        f"a phrase that begins the sentence, with {{{p.same}}} for the name, decides"
                        if claim.one
                        else 'a phrase that begins the sentence decides: "I\'ve …"'
                    )
                    where = (
                        f"may say {claim.phrase!r}{of}"
                        if claim.one
                        else f"has {claim.phrase!r} in the middle of a sentence that may say the opposite"
                    )
                    undecided = undecided or (
                        f"{s.said_by} {where}, and {tools} did not complete{' for it' if of else ''} ({hint})"
                    )
                elif unclear:
                    undecided = undecided or f"{s.said_by} says {claim.phrase!r}{of}, and {unclear}"
                else:
                    wrong.append((claim, why))
            if wrong:
                claim, why = wrong[0]
                of = f" of {claim.one}" if claim.one else ""
                more = f" (nor for {', '.join(str(c.one) for c, _ in wrong[1:])})" if wrong[1:] else ""
                mine = grouped[0][0].get(claim.one or "")
                return self.fail(
                    f"{s.said_by} says {claim.phrase!r}{of}, but {why}{more}",
                    kind="claim_without_action",
                    trace_id=ctx.trace_id,
                    **s.where,
                    phrase=claim.phrase,
                    tools=p.tools,
                    **({"not_done": [c.one for c, _ in wrong]} if names else {}),
                    **({"span_id": mine[-1].span_id} if mine else {}),
                    observed=[{"tool": c.name, "status": c.status, "span_id": c.span_id} for c in calls][:20],
                )
        if undecided:
            return self.inconclusive(undecided, trace_id=ctx.trace_id, claimed=claimed[:50], tools=p.tools)
        who = p.agent or "the reply"
        if backed:
            said_of = list(dict.fromkeys(c["each"] for c in claimed if "each" in c))
            rest = [v for v in names.all if v not in said_of] if names else []
            of = f" of {', '.join(said_of)}" if said_of else ""
            return self.ok(
                f"{who} says {claimed[0]['phrase']!r}{of}, and {backed.name} completed"
                + (" for each" if len(said_of) > 1 else " for it" if of else "")
                + (f" ({who} does not say so of {', '.join(rest)})" if rest else ""),
                trace_id=ctx.trace_id,
                span_id=backed.span_id,
                tool=backed.name,
                claimed=claimed[:50],
                **({"not_said_of": rest} if rest else {}),
            )
        nobody = "no reply says so" if p.agent is None else f"{who} does not say so"
        return self.ok(f"{nobody} (looked for {len(p.claims)} phrases)", claimed=[], tools=p.tools)

    def _backing(
        self,
        s: _Statement,
        grouped: list[tuple[dict[str, list[ToolCall]], dict[str, list[ToolCall]]]],
        p: ClaimedActionParams,
        names: _Names | None,
        claim: _Claim,
    ) -> tuple[ToolCall | None, str | None, str]:
        """(the call that did it, else why that is not known, else why it was not done)"""
        tools, one = " or ".join(p.tools), claim.one
        by_then, sure, all_ = (mine.get(one or "", []) for mine, _ in grouped)
        hidden = [c for c in grouped[0][1].get(one or "", []) if c.status == "completed" or self._open(c)]
        ended = [c for c in sure if c.status == "completed" and c.status_recorded and not c.open]
        done = {
            c.span_id: names.agrees(c, one, p.done_when) if names and one else _agrees(c, p.done_when)
            for c in ended
        }
        if yes := [c for c in ended if done[c.span_id]]:
            return yes[0], None, ""
        unclear = None
        if hidden:
            unclear = f"the trace does not show for which {p.same} {hidden[-1].name} was called"
        elif len(sure) < len(by_then):
            turn = f" (turn {s.where['turn']})" if "turn" in s.where else ""
            unclear = f"the trace does not show whether {tools} was called before it{turn}"
        elif any(v is None for v in done.values()):
            unclear = (
                f"the recorded answer of {tools} does not tell whether {describe_filter(p.done_when or {})}"
                + (" for it" if one else "")
            )
        elif any(self._open(c) for c in by_then if c.span_id not in done):
            unclear = f"what became of the call of {tools} is not known"
        return None, unclear, self._not_done(tools + (" for it" if one else ""), by_then, all_, p.done_when)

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
        tool, for_it, _ = tools.partition(" for it")
        return f"{tool} was called{for_it} only after that" if calls else f"{tool} was never called{for_it}"


def _one_claim(text: str, phrases: list[str]) -> list[_Claim]:
    said, maybe = _said(text, phrases)
    phrase = said or maybe
    return [_Claim(None, phrase, said is not None)] if phrase else []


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
