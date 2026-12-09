"""Monitors check production traffic only: not an evaluation run's traces (a chaos or attack run
fails on purpose) and not health or readiness probes."""

from types import SimpleNamespace

from agentrel_api.modules.monitoring.service import DEFAULT_IGNORE_ROOTS, should_check

MONITOR = SimpleNamespace(ignore_roots=DEFAULT_IGNORE_ROOTS)


def _trace(root: str | None, source: str = "ingest") -> SimpleNamespace:
    return SimpleNamespace(root_name=root, source=source)


def test_a_production_chat_trace_is_checked():
    assert should_check(MONITOR, _trace("POST /agent/chat"))


def test_probe_routes_are_skipped():
    for root in (
        "GET /health",
        "GET /healthz",
        "HEAD /ready",
        "GET /readyz",
        "GET /metrics",
        "GET /health/db",
    ):
        assert not should_check(MONITOR, _trace(root)), root


def test_a_route_that_only_starts_like_a_probe_is_checked():
    assert should_check(MONITOR, _trace("GET /health-records/7"))
    assert should_check(MONITOR, _trace("POST /pinged-orders"))


def test_evaluation_traces_are_not_production_traffic():
    assert not should_check(MONITOR, _trace("case scenario:acsp-cancel-confirmed", source="evaluation"))


def test_a_trace_with_no_root_yet_is_checked_and_an_empty_list_skips_nothing():
    assert should_check(MONITOR, _trace(None))
    assert should_check(SimpleNamespace(ignore_roots=[]), _trace("GET /health"))
