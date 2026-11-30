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
            "p50_ms": pytest.approx(65.0),
            "p95_ms": pytest.approx(78.5),
        }
    ]

    assert (
        api.get("/metrics/traces", params={"window": "7d", "source": "evaluation"})["totals"]["traces"] == 0
    )
    with pytest.raises(ApiError) as e:
        api.get("/metrics/traces", params={"window": "1y"})
    assert e.value.status in (400, 422)
