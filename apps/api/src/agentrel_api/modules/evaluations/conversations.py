"""Several conversations at once in one execution (scenario field `conversations`).

The conversations of a concurrent scenario run in their own sessions against one sandbox and
end up in one trace. The platform's spans of a conversation, and the spans the agent returned
from its turns, carry its id in `agentrel.conversation`; spans the agent exported itself belong
to the conversation of the turn they hang under. So the same trace can be read whole, or one
conversation at a time, also from the database (re-scoring, the mutation lab).
"""

from datetime import datetime
from typing import Any

ATTRIBUTE = "agentrel.conversation"
OVERLAP_CHECK = "conversations_overlapped"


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
