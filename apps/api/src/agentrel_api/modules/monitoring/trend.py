"""A monitor's failure rate over time.

Checked traces of one monitor version, counted per time bucket by when the trace started, so a
chart shows empty buckets as gaps rather than skipping them. The failure rate is failed over
decided (passed + failed) traces, with a 95% Wilson interval: inconclusive and errored checks
are counted but decide nothing. Buckets follow the trace metrics windows, so the two line up.
"""

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from agentrel_api.core.errors import ValidationFailed
from agentrel_api.modules.evaluations.stats import wilson_interval
from agentrel_api.modules.monitoring.models import Monitor
from agentrel_api.modules.tracing import metrics

STATUSES = ("passed", "failed", "inconclusive", "error")


def trend(db: Session, m: Monitor, window: str, version: int | None) -> dict[str, Any]:
    if window not in metrics.WINDOWS:
        raise ValidationFailed(f"window: one of {', '.join(metrics.WINDOWS)}")
    version = m.version if version is None else version
    if not 1 <= version <= m.version:
        raise ValidationFailed(f"version: this monitor has versions 1 to {m.version}")
    step, n, start, end = metrics.bounds(window)
    params = {
        "m": m.id,
        "v": version,
        "start": start,
        "end": end,
        "step": step,
        "n": n,
        "origin": metrics.ORIGIN,
    }
    rows = db.execute(
        text(
            """
            WITH b AS (SELECT generate_series(CAST(:start AS timestamptz),
                                              CAST(:start AS timestamptz) + :step * (:n - 1), :step) AS t),
            ev AS (
              SELECT date_bin(:step, coalesce(e.trace_started_at, e.created_at), :origin) AS t,
                     e.status, av.version AS agent_version
              FROM online_evaluations e
              LEFT JOIN agent_versions av ON av.id = e.agent_version_id
              WHERE e.monitor_id = :m AND e.monitor_version = :v
                AND coalesce(e.trace_started_at, e.created_at) >= :start
                AND coalesce(e.trace_started_at, e.created_at) < :end
                AND NOT EXISTS (
                  SELECT 1 FROM online_evaluations later
                  WHERE later.monitor_id = e.monitor_id AND later.trace_id = e.trace_id
                    AND later.revision > e.revision)
            )
            SELECT b.t AS t,
                   count(*) FILTER (WHERE ev.status = 'passed') AS passed,
                   count(*) FILTER (WHERE ev.status = 'failed') AS failed,
                   count(*) FILTER (WHERE ev.status = 'inconclusive') AS inconclusive,
                   count(*) FILTER (WHERE ev.status = 'error') AS error,
                   coalesce(array_agg(DISTINCT ev.agent_version)
                            FILTER (WHERE ev.agent_version IS NOT NULL), '{}') AS agent_versions
            FROM b LEFT JOIN ev ON ev.t = b.t
            GROUP BY b.t ORDER BY b.t
            """
        ),
        params,
    ).all()

    series = []
    totals = dict.fromkeys(STATUSES, 0)
    for r in rows:
        row = dict(r._mapping)
        for s in STATUSES:
            totals[s] += row[s]
        decided = row["passed"] + row["failed"]
        ci = wilson_interval(row["failed"], decided)
        series.append(
            {
                **row,
                "agent_versions": sorted(row["agent_versions"]),
                "decided": decided,
                "failure_rate": row["failed"] / decided if decided else None,
                "lower": ci[0] if ci else None,
                "upper": ci[1] if ci else None,
            }
        )

    findings = db.execute(
        text(
            """
            SELECT id, kind, title, severity, status, first_seen_at AS at
            FROM findings
            WHERE monitor_id = :m AND first_seen_at >= :start AND first_seen_at < :end
            ORDER BY first_seen_at
            """
        ),
        params,
    ).all()
    return {
        "window": window,
        "monitor_version": version,
        "bucket_seconds": int(step.total_seconds()),
        "start": start,
        "end": end,
        "series": series,
        "totals": {**totals, "decided": totals["passed"] + totals["failed"]},
        "findings": [dict(f._mapping) for f in findings],
    }
