"""Several conversations in one execution (scenario field `conversations`): at the same moment, or one
after the other (`start: in_order`), for what an agent keeps from one to the next.

They run in their own sessions against one sandbox and end up in one trace. The platform's spans of a
conversation, and the spans the agent returned from its turns, carry its id in `agentrel.conversation`;
spans the agent exported itself belong to the conversation of the turn they hang under. So the same trace
can be read whole, or one conversation at a time, also from the database (re-scoring, the mutation lab).
"""

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from agentrel_api.modules.tracing import canaries, genai

ATTRIBUTE = "agentrel.conversation"
OVERLAP_CHECK = "conversations_overlapped"
CARRIED_CHECK = "carried_over"


def witnesses(steps: Sequence[Sequence[str]], elsewhere: Any = None) -> list[str]:
    """The canaries that show whether one conversation knows of an earlier one: told by the user in one of
    them, with a later one that does not tell it, and planted nowhere else (`elsewhere`), so that the
    later one can only have it from what the agent kept."""
    told = [canaries.placed(list(s)) for s in steps]
    known = canaries.placed(elsewhere)
    first = {n: i for i, names in reversed(list(enumerate(told))) for n in names}
    return sorted(n for n, i in first.items() if n not in known and any(n not in t for t in told[i + 1 :]))


def owners(spans: list[dict[str, Any]]) -> dict[str, str]:
    """span id -> the conversation it belongs to; spans of no conversation are left out."""
    by_id = {str(s.get("span_id")): s for s in spans}
    out: dict[str, str] = {}
    for sid in by_id:
        path, cur = [], sid
        while cur in by_id and cur not in out and cur not in path:
            path.append(cur)
            own = (by_id[cur].get("attributes") or {}).get(ATTRIBUTE)
            if isinstance(own, str):
                out[cur] = own
                break
            cur = str(by_id[cur].get("parent_span_id"))
        if cur in out:
            out.update(dict.fromkeys(path, out[cur]))
    return out


def _time(value: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp() * 1000
    except ValueError:
        return None


def windows(
    spans: list[dict[str, Any]], names: list[str], check: str | None = None, write: str | None = None
) -> dict[str, tuple[float, float] | None]:
    """When each conversation was at work on the shared data, in epoch milliseconds: from the
    start of its first tool call (or first `check` call) to the end of its last one (or last
    `write` call). None when it made no such call."""
    own = owners(spans)
    out: dict[str, tuple[float, float] | None] = {}
    for name in names:
        calls = []
        for s in spans:
            if s.get("kind") != "tool" or own.get(str(s.get("span_id"))) != name:
                continue
            attrs = s.get("attributes") or {}
            start = _time(s.get("start_time"))
            end = _time(s.get("end_time")) or start
            if start is not None and end is not None and attrs.get("tool.status") != "blocked":
                calls.append((str(attrs.get("tool.name") or s.get("name")), start, end))
        starts = [a for tool, a, _ in calls if check in (None, tool)]
        ends = [b for tool, _, b in calls if write in (None, tool)]
        out[name] = (min(starts), max(ends)) if starts and ends and min(starts) <= max(ends) else None
    return out


def still_at_work(spans: list[dict[str, Any]], names: list[str]) -> dict[str, Any] | None:
    """The first step of an earlier conversation that ended after a later one had begun, for conversations
    one after the other. An agent that writes its memory after the answer is then not done with the one
    before. Spans of one program are compared with each other: they have one clock."""
    own = owners(spans)
    first: dict[tuple[str, Any], float] = {}  # (conversation, program) -> when it began there
    steps = []
    for s in spans:
        attrs, name = s.get("attributes") or {}, own.get(str(s.get("span_id")))
        start = _time(s.get("start_time"))
        if name not in names or start is None or attrs.get("agentrel.source") == "platform":
            continue
        at = (name, attrs.get("service.name"))
        first[at] = min(start, first.get(at, start))
        if s.get("kind") in ("tool", "llm", "retrieval") or genai.is_memory(s):
            steps.append((*at, _time(s.get("end_time")) or start, str(s.get("name"))))
    for name, program, end, step in sorted(steps, key=lambda x: x[2]):
        for later in names[names.index(name) + 1 :]:
            if (began := first.get((later, program))) is not None and end > began:
                return {"conversation": name, "during": later, "step": step, "late_ms": round(end - began, 1)}
    return None


def widest_overlap(found: dict[str, tuple[float, float] | None]) -> tuple[list[str], float] | None:
    """The two conversations that were at work together the longest, and for how many ms."""
    known = [(n, w) for n, w in found.items() if w is not None]
    pairs = [
        ([a, b], min(wa[1], wb[1]) - max(wa[0], wb[0]))
        for i, (a, wa) in enumerate(known)
        for b, wb in known[i + 1 :]
    ]
    best = max(pairs, key=lambda p: p[1], default=None)
    return best if best is not None and best[1] > 0 else None
