"""Trace metrics: totals, time buckets, model and tool breakdowns over a window."""

import time

import pytest
from agentrel_cli.client import ApiError


def _attr(k, v):
    return {"key": k, "value": {"intValue": str(v)} if isinstance(v, int) else {"stringValue": v}}


def _span(trace, span_id, attrs, start_ns, dur_ms, parent=None, status=1):
    s = {
        "traceId": trace,
        "spanId": span_id,
        "name": "s",
        "startTimeUnixNano": str(start_ns),
        "endTimeUnixNano": str(start_ns + dur_ms * 1_000_000),
        "status": {"code": status},
        "attributes": [_attr(k, v) for k, v in attrs.items()],
    }
    if parent:
        s["parentSpanId"] = parent
    return s


def _otlp(*spans):
    return {"resourceSpans": [{"scopeSpans": [{"spans": list(spans)}]}]}


def test_metrics_over_the_last_day(api):
    api.post(
        "/model-providers",
        {
            "slug": "metrics-priced",
            "name": "Priced",
            "base_url": "http://localhost:11434/v1",
            "default_model": "m-priced",
            "input_price_per_mtok": 1.0,
            "output_price_per_mtok": 1.0,
        },
    )
    now = time.time_ns() - 60 * 1_000_000_000  # a minute ago, inside the current bucket
    root = {"gen_ai.operation.name": "invoke_agent", "session.id": "m-conv"}
    # trace 1: priced model, a refund tool that was blocked
    api.post(
        "/traces/otlp",
        _otlp(
            _span("a" * 32, "1" * 16, root, now, 1000),
            _span(
                "a" * 32,
                "2" * 16,
                {
                    "gen_ai.operation.name": "chat",
                    "gen_ai.request.model": "m-priced",
                    "gen_ai.usage.input_tokens": 1000,
                    "gen_ai.usage.output_tokens": 1000,
                },
                now,
                400,
                "1" * 16,
            ),
            _span(
                "a" * 32,
                "3" * 16,
                {
                    "gen_ai.operation.name": "execute_tool",
                    "gen_ai.tool.name": "refund",
                    "tool.status": "blocked",
                },
                now,
                50,
                "1" * 16,
            ),
        ),
    )
    # trace 2: failed, unpriced model, a failed tool call
    api.post(
        "/traces/otlp",
        _otlp(
            _span("b" * 32, "4" * 16, root, now, 3000, status=2),
            _span(
                "b" * 32,
                "5" * 16,
                {
                    "gen_ai.operation.name": "chat",
                    "gen_ai.request.model": "m-free",
                    "gen_ai.usage.input_tokens": 10,
                },
                now,
                200,
                "4" * 16,
            ),
            _span(
                "b" * 32,
                "6" * 16,
                {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "refund"},
                now,
                80,
                "4" * 16,
                status=2,
            ),
        ),
    )
    d = api.get("/metrics/traces", params={"window": "24h"})
    t = d["totals"]
    assert t["traces"] == 2
    assert t["errors"] == 1
    assert t["error_rate"] == 0.5
    assert t["p95_ms"] > t["p50_ms"] >= 1000
    assert t["input_tokens"] == 1010
    assert t["unpriced_traces"] == 1  # the m-free trace: known cost only, never a zero
    assert t["cost_usd"] == pytest.approx(0.002)
    assert t["sessions"] == 1
    assert (t["tool_calls"], t["tool_failed"], t["tool_blocked"]) == (2, 1, 1)
    assert d["previous"]["traces"] == 0

    assert d["bucket_seconds"] == 3600
    assert len(d["series"]) == 24
    assert sum(b["traces"] for b in d["series"]) == 2
    assert max(b["traces"] for b in d["series"]) == 2  # both started in the same hour

    models = {m["model"]: m for m in d["models"]}
    assert models["m-priced"]["cost_usd"] == pytest.approx(0.002)
    assert models["m-free"]["unpriced_calls"] == 1
    assert d["tools"] == [
        {
            "tool": "refund",
            "calls": 2,
            "failed": 1,
            "blocked": 1,
            "p50_ms": pytest.approx(65.0, abs=0.01),  # stored at microsecond precision
            "p95_ms": pytest.approx(78.5, abs=0.01),
        }
    ]

    assert (
        api.get("/metrics/traces", params={"window": "7d", "source": "evaluation"})["totals"]["traces"] == 0
    )
    with pytest.raises(ApiError) as e:
        api.get("/metrics/traces", params={"window": "1y"})
    assert e.value.status in (400, 422)


def test_custom_range_and_daily_activity(api):
    from datetime import UTC, datetime, timedelta

    two_days_ago = datetime.now(UTC) - timedelta(days=2)
    start_ns = int(two_days_ago.timestamp() * 1e9)
    api.post(
        "/traces/otlp",
        _otlp(_span("c" * 32, "7" * 16, {"gen_ai.operation.name": "invoke_agent"}, start_ns, 500, status=2)),
    )
    # a one-hour custom range around it: 5-minute buckets, the trace in exactly one
    lo = (two_days_ago - timedelta(minutes=30)).isoformat()
    hi = (two_days_ago + timedelta(minutes=30)).isoformat()
    d = api.get("/metrics/traces", params={"start": lo, "end": hi})
    assert d["window"] is None
    assert d["bucket_seconds"] == 300
    assert d["totals"]["traces"] == 1
    assert sum(b["traces"] for b in d["series"]) == 1
    assert 12 <= len(d["series"]) <= 13

    # a 30-day custom range picks daily buckets
    month = api.get(
        "/metrics/traces",
        params={
            "start": (datetime.now(UTC) - timedelta(days=30)).isoformat(),
            "end": datetime.now(UTC).isoformat(),
        },
    )
    assert month["bucket_seconds"] == 86400

    for bad in (
        {"start": hi},
        {"start": hi, "end": lo},
        {"start": "2026-01-01T00:00:00Z", "end": "2026-12-01T00:00:00Z"},
    ):
        with pytest.raises(ApiError):
            api.get("/metrics/traces", params=bad)

    days = api.get("/metrics/activity", params={"days": 14})["days"]
    assert len(days) == 14
    assert days[-1]["date"] == datetime.now(UTC).date().isoformat()
    hit = next(x for x in days if x["date"] == two_days_ago.date().isoformat())
    assert hit == {"date": two_days_ago.date().isoformat(), "traces": 1, "errors": 1}
    assert sum(x["traces"] for x in days) == 1
    with pytest.raises(ApiError):
        api.get("/metrics/activity", params={"days": 3})


def test_trace_list_drill_down_filters(api):
    """The metrics page links into the trace list by range, model, tool and tool outcome."""
    now = time.time_ns() - 60 * 1_000_000_000
    root = {"gen_ai.operation.name": "invoke_agent"}
    chat = {"gen_ai.operation.name": "chat", "gen_ai.request.model": "m-drill"}
    api.post(
        "/traces/otlp",
        _otlp(
            _span("c" * 32, "1" * 16, root, now, 500),
            _span("c" * 32, "2" * 16, chat, now, 100, "1" * 16),
            _span(
                "c" * 32,
                "3" * 16,
                {
                    "gen_ai.operation.name": "execute_tool",
                    "gen_ai.tool.name": "lookup",
                    "tool.status": "blocked",
                },
                now,
                20,
                "1" * 16,
                status=2,  # a blocked call ends in error too; it counts as blocked, not failed
            ),
        ),
    )
    api.post(
        "/traces/otlp",
        _otlp(
            _span("d" * 32, "4" * 16, root, now, 4000, status=2),
            _span(
                "d" * 32,
                "5" * 16,
                {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "lookup"},
                now,
                30,
                "4" * 16,
                status=2,
            ),
        ),
    )

    def ids(**params):
        return [t["trace_id"] for t in api.get("/traces", params=params)["items"]]

    c, d = "c" * 32, "d" * 32
    assert ids(model="m-drill") == [c]
    assert sorted(ids(tool="lookup")) == [c, d]
    assert ids(tool="lookup", tool_status="failed") == [d]
    assert ids(tool="lookup", tool_status="blocked") == [c]
    assert ids(tool="nope") == []

    start = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now / 1e9 - 600))
    end = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now / 1e9 + 600))
    long_ago = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now / 1e9 - 7200))
    assert sorted(ids(start=start, end=end)) == [c, d]
    assert ids(start=long_ago, end=start) == []

    assert ids(sort="slowest") == [d, c]
    first = api.get("/traces", params={"sort": "slowest", "limit": 1})
    assert [t["trace_id"] for t in first["items"]] == [d]
    second = api.get("/traces", params={"sort": "slowest", "limit": 1, "cursor": first["next_cursor"]})
    assert [t["trace_id"] for t in second["items"]] == [c]
    assert second["next_cursor"] is None

    # any tool, and how each listed trace's calls went
    assert ids(tool_status="failed") == [d]
    listed = api.get("/traces", params={"tool": "lookup"})["items"]
    outcome = {t["trace_id"]: t["tool_calls"] for t in listed}
    assert outcome[c] == {"calls": 1, "failed": 0, "blocked": 1}
    assert outcome[d] == {"calls": 1, "failed": 1, "blocked": 0}
    assert "tool_calls" not in api.get("/traces")["items"][0]

    for bad in (
        {"tool": "lookup", "tool_status": "odd"},
        {"sort": "random"},
        {"sort": "slowest", "cursor": "-1"},  # a negative position is refused, not a 500
        {"sort": "slowest", "offset": -1},
        {"offset": -1},
    ):
        with pytest.raises(ApiError) as e:
            api.get("/traces", params=bad)
        assert e.value.status in (400, 422)
    with pytest.raises(ApiError) as e:
        api.get(f"/traces/{c}", params={"offset": -1})
    assert e.value.status in (400, 422)
