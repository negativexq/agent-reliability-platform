"""Whether every span of a trace has arrived, as far as the spans themselves can tell."""

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol


class SpanLike(Protocol):
    span_id: str
    parent_span_id: str | None
    end_time: datetime | None


def trace_complete(spans: Sequence[SpanLike]) -> tuple[bool, str]:
    """Each parent is present and every root ended. Returns the reason when not.

    This is what the spans can show, no more: a child that never arrived under an ended root
    leaves no trace of itself (known-limitations)."""
    ids = {s.span_id for s in spans}
    orphans = sorted({s.parent_span_id for s in spans if s.parent_span_id and s.parent_span_id not in ids})
    if orphans:
        return False, f"parent span(s) {', '.join(orphans[:3])} not received"
    roots = [s for s in spans if not s.parent_span_id]
    if not roots:
        return False, "no root span received"
    if any(r.end_time is None for r in roots):
        return False, "the root span has not ended"
    return True, ""
