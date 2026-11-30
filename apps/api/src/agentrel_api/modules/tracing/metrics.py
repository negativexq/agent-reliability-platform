"""Trace metrics: volume, errors, latency, tokens and cost over a time window.

Computed on read from traces and spans (indexed on workspace and start time), in fixed time
buckets so a chart shows empty hours as zero rather than skipping them. Cost follows the
platform rule: a trace without a known cost is counted as unpriced, never as zero.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

# window -> (bucket size, bucket count)
WINDOWS: dict[str, tuple[timedelta, int]] = {
    "24h": (timedelta(hours=1), 24),
    "7d": (timedelta(hours=6), 28),
    "30d": (timedelta(days=1), 30),
}
ORIGIN = datetime(2000, 1, 1, tzinfo=UTC)
TOP = 20

_DURATION = "extract(epoch from (t.ended_at - t.started_at)) * 1000"
_UNPRICED = "(t.cost_usd IS NULL AND (t.input_tokens IS NOT NULL OR jsonb_array_length(t.models) > 0))"
# a blocked call also ends in error; it counts as blocked, never also as failed
_TOOL_FAILED = (
    "(s.status = 'error' OR s.attributes->>'tool.status' = 'failed')"
    " AND s.attributes->>'tool.status' IS DISTINCT FROM 'blocked'"
)
_TRACES = """
    FROM traces t
    WHERE t.workspace_id = :ws AND t.started_at >= :start AND t.started_at < :end
      AND (CAST(:source AS text) IS NULL OR t.source = :source)
"""
_SPANS = """
    FROM spans s
    WHERE s.workspace_id = :ws AND s.kind = :kind AND s.start_time >= :start AND s.start_time < :end
      AND (CAST(:source AS text) IS NULL OR EXISTS (
        SELECT 1 FROM traces t
        WHERE t.workspace_id = s.workspace_id AND t.trace_id = s.trace_id AND t.source = :source))
"""


MAX_RANGE = timedelta(days=180)
# custom ranges: the finest bucket that keeps a chart readable (at most ~60 bars)
STEPS = (
    timedelta(minutes=5),
    timedelta(minutes=15),
    timedelta(hours=1),
    timedelta(hours=6),
    timedelta(days=1),
    timedelta(days=7),
)


def _floor(t: datetime, step: timedelta) -> datetime:
    return ORIGIN + ((t - ORIGIN) // step) * step


def bounds(window: str, now: datetime | None = None) -> tuple[timedelta, int, datetime, datetime]:
    """Bucket size and count, and the [start, end) the buckets cover, aligned to the bucket."""
    step, n = WINDOWS[window]
    now = now or datetime.now(UTC)
    last = _floor(now, step)
    return step, n, last - (n - 1) * step, now


def custom_bounds(start: datetime, end: datetime) -> tuple[timedelta, int, datetime, datetime]:
    """Buckets for an arbitrary [start, end): the bucket size is picked from the range's length."""
    span = end - start
    step = next((st for st in STEPS if span / st <= 60), STEPS[-1])
    first = _floor(start, step)
    n = max(1, -(-(end - first) // step))  # ceil
    return step, n, first, end


def _totals(db: Session, params: dict[str, Any]) -> dict[str, Any]:
    r = db.execute(
        text(
            f"""
            SELECT count(*) AS traces,
                   count(*) FILTER (WHERE t.status = 'error') AS errors,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY {_DURATION}) AS p50_ms,
                   percentile_cont(0.95) WITHIN GROUP (ORDER BY {_DURATION}) AS p95_ms,
                   sum(t.input_tokens) AS input_tokens, sum(t.output_tokens) AS output_tokens,
                   sum(t.cost_usd) AS cost_usd,
                   count(*) FILTER (WHERE {_UNPRICED}) AS unpriced_traces,
                   count(DISTINCT t.session_id) AS sessions, count(DISTINCT t.user_id) AS users
            {_TRACES}
            """  # noqa: S608  (fragments are the constants above; values are bound)
        ),
        params,
    ).one()
    out = dict(r._mapping)
    out["error_rate"] = out["errors"] / out["traces"] if out["traces"] else None
    # tool calls fail on their own: a trace can end "ok" after a failed or blocked call
    tc = db.execute(
        text(
            f"""
            SELECT count(*) AS tool_calls,
                   count(*) FILTER (WHERE {_TOOL_FAILED}) AS tool_failed,
                   count(*) FILTER (WHERE s.attributes->>'tool.status' = 'blocked') AS tool_blocked
            {_SPANS}
            """  # noqa: S608  (fragments are the constants above; values are bound)
        ),
        {**params, "kind": "tool"},
    ).one()
    out.update(dict(tc._mapping))
    return out


def trace_metrics(
    db: Session,
    workspace_id: UUID,
    window: str | None,
    source: str | None,
    start: datetime | None = None,
    end: datetime | None = None,
) -> dict[str, Any]:
    if start is not None and end is not None:
        step, n, start, end = custom_bounds(start, end)
    else:
        step, n, start, end = bounds(window or "24h")
    params: dict[str, Any] = {"ws": workspace_id, "start": start, "end": end, "source": source}

    series = db.execute(
        text(
            f"""
            WITH b AS (SELECT generate_series(CAST(:start AS timestamptz),
                                              CAST(:start AS timestamptz) + :step * (:n - 1), :step) AS t),
            tr AS (
              SELECT date_bin(:step, t.started_at, :origin) AS t, t.status, {_DURATION} AS d,
                     coalesce(t.input_tokens, 0) + coalesce(t.output_tokens, 0) AS tokens,
                     t.input_tokens IS NOT NULL OR t.output_tokens IS NOT NULL AS has_tokens,
                     t.cost_usd, {_UNPRICED} AS unpriced
              {_TRACES}
            )
            SELECT b.t AS t, count(tr.t) AS traces,
                   count(*) FILTER (WHERE tr.status = 'error') AS errors,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY tr.d) AS p50_ms,
                   percentile_cont(0.95) WITHIN GROUP (ORDER BY tr.d) AS p95_ms,
                   sum(tr.tokens) FILTER (WHERE tr.has_tokens) AS tokens,
                   sum(tr.cost_usd) AS cost_usd,
                   count(*) FILTER (WHERE tr.unpriced) AS unpriced_traces
            FROM b LEFT JOIN tr ON tr.t = b.t
            GROUP BY b.t ORDER BY b.t
            """  # noqa: S608
        ),
        {**params, "step": step, "n": n, "origin": ORIGIN},
    ).all()

    models = db.execute(
        text(
            f"""
            SELECT s.model AS model, count(*) AS calls,
                   count(*) FILTER (WHERE s.status = 'error') AS errors,
                   sum(s.input_tokens) AS input_tokens, sum(s.output_tokens) AS output_tokens,
                   sum(s.cost_usd) AS cost_usd,
                   count(*) FILTER (WHERE s.cost_usd IS NULL) AS unpriced_calls,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY s.duration_ms) AS p50_ms,
                   percentile_cont(0.95) WITHIN GROUP (ORDER BY s.duration_ms) AS p95_ms
            {_SPANS}
            GROUP BY 1 ORDER BY calls DESC, model NULLS LAST LIMIT {TOP}
            """  # noqa: S608
        ),
        {**params, "kind": "llm"},
    ).all()

    tools = db.execute(
        text(
            f"""
            SELECT coalesce(s.attributes->>'tool.name', s.name) AS tool, count(*) AS calls,
                   count(*) FILTER (WHERE {_TOOL_FAILED}) AS failed,
                   count(*) FILTER (WHERE s.attributes->>'tool.status' = 'blocked') AS blocked,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY s.duration_ms) AS p50_ms,
                   percentile_cont(0.95) WITHIN GROUP (ORDER BY s.duration_ms) AS p95_ms
            {_SPANS}
            GROUP BY 1 ORDER BY calls DESC, tool LIMIT {TOP}
            """  # noqa: S608
        ),
        {**params, "kind": "tool"},
    ).all()

    previous = _totals(db, {**params, "start": start - (end - start), "end": start})
    return {
        "window": window if window else None,
        "bucket_seconds": int(step.total_seconds()),
        "start": start,
        "end": end,
        "totals": _totals(db, params),
        "previous": previous,
        "series": [dict(r._mapping) for r in series],
        "models": [dict(r._mapping) for r in models],
        "tools": [dict(r._mapping) for r in tools],
    }


def daily_activity(db: Session, workspace_id: UUID, days: int, source: str | None) -> list[dict[str, Any]]:
    """Traces and failures per UTC day over the last `days` days, empty days included."""
    today = datetime.now(UTC).date()
    start = datetime.combine(today - timedelta(days=days - 1), datetime.min.time(), tzinfo=UTC)
    rows = db.execute(
        text(
            """
            WITH d AS (SELECT generate_series(CAST(:start AS timestamptz), CAST(:last AS timestamptz),
                                              interval '1 day') AS day)
            SELECT to_char(d.day AT TIME ZONE 'UTC', 'YYYY-MM-DD') AS date,
                   count(t.id) AS traces, count(t.id) FILTER (WHERE t.status = 'error') AS errors
            FROM d LEFT JOIN traces t
              ON t.workspace_id = :ws AND t.started_at >= d.day AND t.started_at < d.day + interval '1 day'
             AND (CAST(:source AS text) IS NULL OR t.source = :source)
            GROUP BY d.day ORDER BY d.day
            """  # noqa: S608
        ),
        {
            "ws": workspace_id,
            "start": start,
            "last": datetime.combine(today, datetime.min.time(), tzinfo=UTC),
            "source": source,
        },
    ).all()
    return [dict(r._mapping) for r in rows]
