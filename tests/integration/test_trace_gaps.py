"""Whether an evaluation's traces are complete is read from its own workspace's spans only.

Trace ids are unique per workspace, not globally: another tenant can send spans with the same
trace id, and they must not fill the gaps of (or add gaps to) this workspace's trace."""

from datetime import UTC, datetime

import pytest

pytestmark = pytest.mark.integration


def test_another_workspaces_spans_do_not_complete_a_trace(db):
    from agentrel_api.core.db import session_scope
    from agentrel_api.modules.evaluations.service import trace_gaps
    from agentrel_api.modules.identity.models import Workspace
    from agentrel_api.modules.tracing.models import Span

    tid, root, child = "c" * 32, "1" * 16, "2" * 16
    now = datetime.now(UTC)
    with session_scope() as s:
        mine = s.query(Workspace).first()
        other = Workspace(slug="other-tenant", name="Other tenant")
        s.add(other)
        s.flush()

        def span(ws, sid, parent=None):
            s.add(
                Span(
                    workspace_id=ws.id,
                    trace_id=tid,
                    span_id=sid,
                    parent_span_id=parent,
                    name="x",
                    start_time=now,
                    end_time=now,
                    attributes={},
                )
            )

        span(mine, child, parent=root)  # this workspace has only the child: its parent is missing
        span(other, root)  # the other tenant has a root span with the same ids
        span(other, child, parent=root)
        mine_id, other_id = mine.id, other.id

    with session_scope() as s:
        gaps = trace_gaps(s, [(mine_id, tid)])
        assert "parent" in gaps[tid]
        assert trace_gaps(s, [(other_id, tid)]) == {}
