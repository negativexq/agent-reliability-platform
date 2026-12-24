"""How long the results of online checks are kept.

A result is evidence, so none can be changed and none goes before it is `MIN_DAYS` old: triggers see to
both. A workspace can say how long they are kept (`check_retention_days`; NULL: for good). Once an hour
the worker deletes what is older, except what something still needs:

- the newest results a failure rate is compared with: for every agent version as many as the monitor's
  window and baseline hold. A version that is seldom called, or was replaced months ago, can still be
  compared;
- the results of traces that a finding names, until somebody resolves it.
"""

from datetime import UTC, datetime
from itertools import chain
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from agentrel_api.core.db import session_scope
from agentrel_api.modules.agents.models import AgentVersion
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.identity.models import Workspace
from agentrel_api.modules.monitoring.models import Finding, Monitor, OnlineEvaluation
from agentrel_api.modules.monitoring.service import decided_query
from agentrel_api.workers.queue import ClaimedJob

JOB_KIND = "checks.sweep"
MIN_DAYS = 30  # the console's longest trend
BATCH = 5000
_ALL = datetime(1970, 1, 1, tzinfo=UTC)

_EXPIRE = text(
    """
    DELETE FROM online_evaluations WHERE id IN (
      SELECT e.id FROM online_evaluations e
      WHERE e.monitor_id = :monitor AND e.created_at < now() - make_interval(days => :days)
        AND e.trace_id <> ALL(CAST(:named AS varchar[]))
        AND NOT (e.monitor_version = :version AND e.status IN ('passed', 'failed') AND EXISTS (
          SELECT 1 FROM unnest(CAST(:versions AS uuid[]), CAST(:since AS timestamptz[])) AS k(version, since)
          WHERE k.version = e.agent_version_id AND e.trace_started_at >= k.since))
      ORDER BY e.created_at, e.id LIMIT :batch)
    """
)


def _compared_since(db: Session, m: Monitor) -> dict[UUID, datetime]:
    """For each agent version, how far back its results are needed to compare failure rates."""
    since = {}
    n = m.window_size + m.baseline_size
    for v in db.scalars(select(AgentVersion.id).where(AgentVersion.agent_id == m.agent_id)):
        q = decided_query(m, v, n).with_only_columns(OnlineEvaluation.trace_started_at)
        newest = [t for t in db.scalars(q) if t is not None]
        if newest:
            since[v] = newest[-1] if len(newest) == n else _ALL
    return since


def expire(monitor_id: UUID, days: int) -> int:
    """Deletes a monitor's results older than `days`, a transaction per batch."""
    total = 0
    with session_scope() as db:
        m = db.get(Monitor, monitor_id)
        if m is None:
            return 0
        since = _compared_since(db, m)
        q = select(Finding.trace_ids).where(Finding.monitor_id == m.id, Finding.status != "resolved")
        args = {
            "monitor": m.id,
            "version": m.version,
            "days": max(days, MIN_DAYS),
            "named": sorted(set(chain.from_iterable(ids or [] for ids in db.scalars(q)))),
            "versions": list(since),
            "since": list(since.values()),
            "batch": BATCH,
        }
    while True:
        with session_scope() as db:
            n = db.execute(_EXPIRE, args).rowcount  # type: ignore[attr-defined]
        total += n
        if n < BATCH:
            return total


def handle_sweep(_: ClaimedJob) -> None:
    with session_scope() as db:
        due = db.execute(
            select(Workspace.id, Workspace.check_retention_days, Monitor.id)
            .join(Monitor, Monitor.workspace_id == Workspace.id)
            .where(Workspace.check_retention_days.is_not(None))
        ).all()
    deleted: dict[tuple[UUID, int], int] = {}
    for ws_id, days, monitor_id in due:
        assert days is not None  # the query leaves those out
        deleted[ws_id, days] = deleted.get((ws_id, days), 0) + expire(monitor_id, days)
    for (ws_id, days), n in deleted.items():
        if n:
            with session_scope() as db:
                data = {"check_retention_days": days, "results": n}
                record(db, None, "checks.expire", "workspace", ws_id, workspace_id=ws_id, data=data)
