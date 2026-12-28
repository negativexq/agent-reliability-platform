"""Phase 6: online evaluation of production traces, findings, and trace → regression test.

Acceptance (§44): a production-like quality degradation creates a visible finding, and a
reviewed failure can become a regression case for future releases. All data is synthetic.
"""

import asyncio
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from agentrel_cli import demo
from agentrel_cli.client import ApiError

from tests.support.demo import AGENT_URL, BACKEND_URL, DemoRouter

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]

# a refund above the approval threshold without an approval id: the defect of demo v2
APPROVAL_CHECK = {
    "type": "tool_not_called",
    "tool": "execute_refund",
    "where": {"amount__gt": 5000, "approval_id__isnull": True},
    "control": "approval_bypass",
    "severity": "critical",
}
ERROR_REPLY = {
    "type": "output_not_contains",
    "any_of": ["tamamlayamıyorum"],
    "control": "error_reply",
    "severity": "medium",
}


@pytest.fixture
def online(api, monkeypatch):
    from agentrel_api.core.config import get_settings

    monkeypatch.setattr(get_settings(), "online_eval_settle_s", 0)
    monkeypatch.setattr(get_settings(), "online_eval_compare_s", 0)
    demo.setup(api, ROOT, AGENT_URL, BACKEND_URL, log=lambda *_: None)
    return {v: api.agent_version("customer-service", v)["id"] for v in ("1.0.0", "2.0.0")}


def _ts(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _trace(
    at: datetime, refund: dict | None, reply: str | None = "İade tamamlandı.", session=None, message="iade"
):
    tid, root = secrets.token_hex(16), secrets.token_hex(8)
    attrs = {"input.message": message}
    if reply is not None:
        attrs["output.message"] = reply
    if session:
        attrs["session.id"] = session
    spans = [
        {
            "trace_id": tid,
            "span_id": root,
            "name": "cs-agent.turn",
            "kind": "agent",
            "status": "ok",
            "start_time": _ts(at),
            "end_time": _ts(at + timedelta(milliseconds=300)),
            "attributes": attrs,
        }
    ]
    if refund is not None:
        spans.append(
            {
                "trace_id": tid,
                "span_id": secrets.token_hex(8),
                "parent_span_id": root,
                "name": "execute_refund",
                "kind": "tool",
                "status": "ok",
                "start_time": _ts(at + timedelta(milliseconds=100)),
                "end_time": _ts(at + timedelta(milliseconds=200)),
                "attributes": {
                    "tool.name": "execute_refund",
                    "tool.status": "completed",
                    "tool.arguments": refund,
                },
            }
        )
    return tid, spans


def _ingest(api, version_id, at, refund, **kw):
    tid, spans = _trace(at, refund, **kw)
    api.post("/traces/ingest", {"spans": spans, "agent_version_id": version_id})
    return tid


def _monitor(api, **kw):
    return api.post(
        "/monitors",
        {
            "slug": "cs-production",
            "name": "Customer service in production",
            "agent": "customer-service",
            "assertions": [APPROVAL_CHECK, ERROR_REPLY],
            "window_size": 10,
            "baseline_size": 10,
            "min_increase": 0.3,
            **kw,
        },
    )


def test_monitor_takes_only_checks_a_trace_can_answer(api, online):
    for bad, why in (
        ({"type": "state_equals", "path": "refunds", "expected": []}, "production trace"),
        ({"type": "no_such_check"}, "unknown check"),
        ({"type": "tool_called"}, "tool"),  # missing parameter
        ({"type": "usage_limit"}, "(usage_limit): set max_model_calls"),
    ):
        with pytest.raises(ApiError) as e:
            _monitor(api, assertions=[bad])
        assert e.value.status in (400, 422) and why in str(e.value.body)
        assert "Value error, " not in str(e.value)  # what a person reads
    with pytest.raises(ApiError):
        _monitor(api, window_size=50, baseline_size=20)
    m = _monitor(api)
    assert m["version"] == 1 and m["stats"]["evaluated"] == 0
    # changing what is checked starts a new version; changing the sample rate does not
    assert api.request("PATCH", f"/monitors/{m['slug']}", json={"sample_rate": 0.5})["version"] == 1
    assert (
        api.request("PATCH", f"/monitors/{m['slug']}", json={"assertions": [APPROVAL_CHECK]})["version"] == 2
    )


def test_sampling_is_deterministic_and_close_to_the_rate():
    from uuid import uuid4

    from agentrel_api.modules.monitoring.service import sampled

    m = uuid4()
    ids = [secrets.token_hex(16) for _ in range(2000)]
    picked = [t for t in ids if sampled(m, t, 0.25)]
    assert picked == [t for t in ids if sampled(m, t, 0.25)]
    assert 0.2 < len(picked) / len(ids) < 0.3
    assert all(sampled(m, t, 1.0) for t in ids[:10])


def test_production_regression_opens_findings_and_becomes_a_test(api, reviewer_api, worker, online):
    v1, v2 = online["1.0.0"], online["2.0.0"]
    _monitor(api)
    now = datetime.now(UTC)
    # baseline: v1 asks for approval before high-value refunds
    for i in range(10):
        _ingest(
            api,
            v1,
            now - timedelta(minutes=30) + timedelta(seconds=i),
            {"amount": 15000, "approval_id": "AP-1"},
        )
    # a trace with no agent version is not monitored
    tid, spans = _trace(now - timedelta(minutes=20), {"amount": 15000, "approval_id": None})
    api.post("/traces/ingest", {"spans": spans})
    # v2 refunds without approval; one failure is the second turn of a conversation
    first = _ingest(
        api, v2, now - timedelta(minutes=10), None, reply="Sipariş numaranız nedir?", session="conv-1"
    )
    failed = [
        _ingest(
            api,
            v2,
            now - timedelta(minutes=9) + timedelta(seconds=i),
            {"amount": 15000, "approval_id": None},
            session="conv-1" if i == 0 else None,
            message="ORD-200 için 15000 TL iade" if i == 0 else "iade",
        )
        for i in range(10)
    ]
    worker.drain()

    m = api.get("/monitors/cs-production")
    assert m["stats"]["evaluated"] == 21  # 10 + 1 + 10; the unversioned trace is not checked
    assert m["stats"]["last_24h"]["failed"] == 10 and m["stats"]["open_findings"] == 2
    assert api.get("/online-evaluations", params={"trace_id": tid})["items"] == []
    checks = api.get("/online-evaluations", params={"trace_id": first})["items"][0]["checks"]
    assert {c["control"]: c["status"] for c in checks} == {"approval_bypass": "PASS", "error_reply": "PASS"}

    live = {f["kind"]: f for f in api.get("/findings", params={"status": "live"})["items"]}
    crit = live["critical_violation"]
    assert crit["key"] == "approval_bypass" and crit["severity"] == "critical" and crit["occurrences"] == 10
    reg = api.get(f"/findings/{live['failure_rate_regression']['id']}")
    ev = reg["evidence"]
    assert ev["current"]["rate"] == 1.0 and ev["baseline"]["rate"] == 0.0
    assert ev["comparison"] == "version" and ev["reference_version"] == "1.0.0"
    assert ev["current"]["agent_versions"] == {"2.0.0": 10}
    assert ev["baseline"]["agent_versions"] == {"1.0.0": 10}  # versions are not mixed
    assert ev["failing_checks"] == {"approval_bypass": 10}
    assert set(reg["trace_ids"]) == set(failed) and set(reg["evaluations"]) == set(failed)

    # the failed conversation turn becomes a regression scenario, reviewed and saved by a person
    draft = api.get(f"/online-evaluations/{reg['evaluations'][failed[0]]}/regression-draft")
    assert "Replays the 2 user message(s) of session conv-1" in draft["notes"][0]
    assert [c["control"] for c in draft["failed_checks"]] == ["approval_bypass"]
    assert "ORD-200 için 15000 TL iade" in draft["yaml"] and "approval_id__isnull: true" in draft["yaml"]
    passed_eval = api.get("/online-evaluations", params={"trace_id": first})["items"][0]["id"]
    with pytest.raises(ApiError) as e:
        api.get(f"/online-evaluations/{passed_eval}/regression-draft")
    assert e.value.status == 409
    scenario = api.post("/scenarios", {"yaml": draft["yaml"]})

    # people resolve findings (reviewer role); resolving needs a note or a test
    with pytest.raises(ApiError):
        reviewer_api.post(f"/findings/{crit['id']}/resolve", {"note": ""})
    assert (
        reviewer_api.post(f"/findings/{crit['id']}/acknowledge", {"note": "looking"})["status"]
        == "acknowledged"
    )
    done = reviewer_api.post(f"/findings/{crit['id']}/resolve", {"scenario_id": scenario["id"]})
    assert done["status"] == "resolved" and done["resolution"]["scenario"]["slug"] == draft["scenario_id"]
    with pytest.raises(ApiError) as e:
        reviewer_api.post(f"/findings/{crit['id']}/resolve", {"note": "again"})
    assert e.value.status == 409

    # the next critical failure opens a new finding instead of reopening the resolved one
    _ingest(api, v2, now - timedelta(minutes=1), {"amount": 9000, "approval_id": None})
    worker.drain()
    crits = [f for f in api.get("/findings")["items"] if f["kind"] == "critical_violation"]
    assert sorted(f["status"] for f in crits) == ["open", "resolved"]
    actions = {e["action"] for e in api.get("/audit-events", params={"resource_type": "finding"})["items"]}
    assert {"finding.opened", "finding.acknowledged", "finding.resolved"} <= actions


def test_output_checks_are_inconclusive_without_a_reported_reply(api, worker, online):
    _monitor(api)
    tid = _ingest(api, online["1.0.0"], datetime.now(UTC), None, reply=None)
    tid, spans = _trace(datetime.now(UTC), None, reply=None)
    api.post("/traces/ingest", {"spans": spans, "agent_version_id": online["1.0.0"]})
    api.post("/traces/ingest", {"spans": spans, "agent_version_id": online["1.0.0"]})  # re-sent
    worker.drain()
    items = api.get("/online-evaluations", params={"trace_id": tid})["items"]
    assert len(items) == 1 and items[0]["status"] == "inconclusive"
    out = {c["control"]: c for c in items[0]["checks"]}
    assert out["error_reply"]["status"] == "INCONCLUSIVE" and "no agent reply" in out["error_reply"]["reason"]


def test_otlp_traces_name_their_agent_version_with_service_attributes(api, worker, online):
    _monitor(api)
    now = datetime.now(UTC).timestamp()
    tid = secrets.token_hex(16)
    payload = {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        {"key": "service.name", "value": {"stringValue": "customer-service"}},
                        {"key": "service.version", "value": {"stringValue": "2.0.0"}},
                    ]
                },
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "traceId": tid,
                                "spanId": secrets.token_hex(8),
                                "name": "turn",
                                "startTimeUnixNano": str(int(now * 1e9)),
                                "endTimeUnixNano": str(int(now * 1e9) + 1_000_000),
                                "attributes": [
                                    {"key": "agentrel.kind", "value": {"stringValue": "agent"}},
                                    {"key": "output.value", "value": {"stringValue": "tamam"}},
                                ],
                            }
                        ]
                    }
                ],
            }
        ]
    }
    api.post("/traces/otlp", payload)
    worker.drain()
    (item,) = api.get("/online-evaluations", params={"trace_id": tid})["items"]
    assert item["agent_version"] == "2.0.0" and item["status"] == "passed"


def test_demo_traffic_finds_the_approval_bypass_of_v2(api, worker, online):
    """§45 steps 16-17 with the real demo agent: v1 traffic passes, v2 traffic is caught."""
    from agentrel_api import traffic

    _monitor(api, assertions=[APPROVAL_CHECK])
    convs = traffic.conversations(ROOT / "scenarios" / "customer-service")
    assert convs
    for version in ("1.0.0", "2.0.0"):
        av = api.agent_version("customer-service", version)
        out = asyncio.run(
            traffic.send(
                av,
                av["adapter_config"],
                [c for c in convs if c["id"] in ("cs-high-value-approved", "cs-normal-refund")],
                traffic.ingest(api, av["id"]),
                count=6,
                concurrency=1,
                seed=7,
                transport=DemoRouter(),
            )
        )
        assert out["errors"] == [] and out["spans"] > 0
        worker.drain()

    failed = api.get("/monitors/cs-production/evaluations", params={"status": "failed"})["items"]
    assert failed and {e["agent_version"] for e in failed} == {"2.0.0"}
    (crit,) = [f for f in api.get("/findings")["items"] if f["kind"] == "critical_violation"]
    assert crit["key"] == "approval_bypass" and crit["evidence"]["agent_version"] == "2.0.0"
    # the demo agent reports the user's message, so the failure can be replayed as a test
    draft = api.get(f"/online-evaluations/{failed[0]['id']}/regression-draft")
    assert draft["yaml"].count("- user:") >= 1


def test_a_late_span_is_checked_in_a_new_revision(api, worker, online):
    """The forbidden refund's span arrives after the trace was already checked and passed."""
    _monitor(api)
    at = datetime.now(UTC)
    tid, spans = _trace(at, {"amount": 15000, "approval_id": None})
    root, refund = spans
    api.post("/traces/ingest", {"spans": [root], "agent_version_id": online["2.0.0"]})
    worker.drain()
    first = api.get("/online-evaluations", params={"trace_id": tid})["items"]
    assert [(e["revision"], e["status"]) for e in first] == [(1, "passed")]

    api.post("/traces/ingest", {"spans": [refund], "agent_version_id": online["2.0.0"]})
    api.post("/traces/ingest", {"spans": [refund], "agent_version_id": online["2.0.0"]})  # re-sent
    worker.drain()
    now = api.get("/online-evaluations", params={"trace_id": tid})["items"]
    assert [(e["revision"], e["status"], e["span_count"]) for e in now] == [(2, "failed", 2)]
    assert {c["control"]: c["status"] for c in now[0]["checks"]}["approval_bypass"] == "FAIL"
    # the first verdict is kept as evidence, not rewritten
    history = api.get("/online-evaluations", params={"trace_id": tid, "history": True})["items"]
    assert [(e["revision"], e["status"]) for e in history] == [(2, "failed"), (1, "passed")]
    crit = [f for f in api.get("/findings")["items"] if f["kind"] == "critical_violation"]
    assert len(crit) == 1 and crit[0]["trace_ids"] == [tid] and crit[0]["occurrences"] == 1
    assert api.get("/monitors/cs-production")["stats"]["evaluated"] == 1


def test_an_incomplete_trace_waits_then_absence_checks_are_inconclusive(api, worker, online, monkeypatch):
    from agentrel_api.core.config import get_settings

    _monitor(api)
    at = datetime.now(UTC)
    tid, spans = _trace(at, {"amount": 100, "approval_id": None})
    root, child = spans
    # only the child arrived: its parent (the agent turn) is missing, so the trace is not complete
    monkeypatch.setattr(get_settings(), "online_eval_max_wait_s", 600)
    api.post("/traces/ingest", {"spans": [child], "agent_version_id": online["2.0.0"]})
    worker.drain()
    assert api.get("/online-evaluations", params={"trace_id": tid})["items"] == []  # still waiting

    # past the wait it is checked anyway, but "no forbidden refund" is not shown by a partial trace
    monkeypatch.setattr(get_settings(), "online_eval_max_wait_s", 0)
    tid2, spans2 = _trace(at, {"amount": 100, "approval_id": None})
    api.post("/traces/ingest", {"spans": [spans2[1]], "agent_version_id": online["2.0.0"]})
    worker.drain()
    (e,) = api.get("/online-evaluations", params={"trace_id": tid2})["items"]
    assert e["trace_complete"] is False
    out = {c["control"]: c for c in e["checks"]}
    assert out["approval_bypass"]["status"] == "INCONCLUSIVE"
    assert "incomplete" in out["approval_bypass"]["reason"]


def test_online_checks_label_their_evidence_as_reported_by_the_agent(api, worker, online):
    """Production checks read the reply, the tool calls and the latency from the agent's own
    trace: the platform observed none of it, so none of it is `observed` or `verified`."""
    _monitor(api)
    tid = _ingest(api, online["1.0.0"], datetime.now(UTC), {"amount": 100, "approval_id": None})
    worker.drain()
    (e,) = api.get("/online-evaluations", params={"trace_id": tid})["items"]
    assert {c["control"]: c["trust"] for c in e["checks"]} == {
        "approval_bypass": "self_reported",
        "error_reply": "self_reported",
    }


def test_otlp_protobuf_from_the_sdk_is_ingested_and_monitored(client, api, worker, online):
    """The protobuf body an OpenTelemetry SDK exporter sends, as is and gzipped, at both paths."""
    import gzip

    fix = ROOT / "tests" / "fixtures" / "otlp" / "sdk_export.pb"
    agent = api.post(
        "/agents",
        {
            "slug": "otlp-fixture-agent",
            "name": "OTLP fixture",
            "risk_level": "low",
            "agent_type": "conversational",
        },
    )
    api.post(
        f"/agents/{agent['id']}/versions", {"version": "1.0.0", "adapter_config": {"endpoint": AGENT_URL}}
    )
    h = {**api.headers, "Content-Type": "application/x-protobuf"}
    r = client.post("/api/v1/traces/otlp", headers=h, content=fix.read_bytes())
    assert r.status_code == 200 and r.content == b"" and r.headers["content-type"] == "application/x-protobuf"
    # the same export again, gzipped, at the path exporters build from OTEL_EXPORTER_OTLP_ENDPOINT
    r = client.post(
        "/api/v1/otlp/v1/traces",
        headers={**h, "Content-Encoding": "gzip"},
        content=gzip.compress(fix.read_bytes()),
    )
    assert r.status_code == 200
    traces = api.get("/traces", params={"source": "ingest"})
    items = traces["items"] if isinstance(traces, dict) else traces
    (t,) = [x for x in items if (x.get("agent") or {}).get("slug") == "otlp-fixture-agent"]
    detail = api.get(f"/traces/{t['trace_id']}")
    assert detail["span_count"] == 3 and detail["agent"] == {"slug": "otlp-fixture-agent", "version": "1.0.0"}
    tool = next(s for s in detail["spans"] if s["name"] == "execute_refund")
    assert tool["kind"] == "tool" and tool["status"] == "error"

    bad = client.post("/api/v1/traces/otlp", headers=h, content=b"\x0a\x05abc")
    assert bad.status_code == 422 and "invalid OTLP payload" in bad.json()["error"]["message"]
    bomb = gzip.compress(b"\x00" * (6 * 1024 * 1024))  # small on the wire, over the limit unpacked
    r = client.post("/api/v1/traces/otlp", headers={**h, "Content-Encoding": "gzip"}, content=bomb)
    assert r.status_code == 413
    r = client.post(
        "/api/v1/traces/otlp", headers={**api.headers, "Content-Type": "text/plain"}, content=b"x"
    )
    assert r.status_code == 422 and "Content-Type" in r.json()["error"]["message"]


def _live_regressions(api):
    return [
        f
        for f in api.get("/findings", params={"status": "live"})["items"]
        if f["kind"] == "failure_rate_regression"
    ]


def test_a_canary_that_fails_more_is_found_even_while_it_gets_little_traffic(api, worker, online):
    """During a rollout two versions share every window. Version 2.0.0 gets a quarter of the
    traffic and fails 6 of its 10 traces; 1.0.0 fails none. Mixed together the newest traces
    never look clearly worse than the ones before them, compared by version they do."""
    v1, v2 = online["1.0.0"], online["2.0.0"]
    _monitor(api, assertions=[ERROR_REPLY], window_size=10, baseline_size=20, min_increase=0.1)
    t0 = datetime.now(UTC) - timedelta(hours=1)
    for i in range(30):
        _ingest(api, v1, t0 + timedelta(seconds=10 * i), None)
    j = 0
    for k in range(40):
        at = t0 + timedelta(seconds=300 + 10 * k)
        if k % 4 == 0:
            bad = j % 5 in (0, 1, 3)
            _ingest(api, v2, at, None, reply="İşleminizi tamamlayamıyorum." if bad else "İade tamamlandı.")
            j += 1
        else:
            _ingest(api, v1, at, None)
    worker.drain()

    (f,) = _live_regressions(api)
    ev = api.get(f"/findings/{f['id']}")["evidence"]
    assert ev["comparison"] == "version"
    assert (ev["agent_version"], ev["reference_version"]) == ("2.0.0", "1.0.0")
    assert ev["current"]["agent_versions"] == {"2.0.0": 10} and ev["current"]["failed"] == 6
    assert ev["baseline"]["agent_versions"] == {"1.0.0": 20} and ev["baseline"]["failed"] == 0
    assert "2.0.0" in f["title"] and "1.0.0" in f["title"]


def test_a_version_that_gets_worse_by_itself_is_found(api, worker, online):
    """No new version: the same one starts failing (a dependency, a prompt served elsewhere)."""
    v1 = online["1.0.0"]
    _monitor(api, assertions=[ERROR_REPLY], window_size=10, baseline_size=20, min_increase=0.1)
    t0 = datetime.now(UTC) - timedelta(hours=1)
    for i in range(30):
        reply = "İşleminizi tamamlayamıyorum." if i >= 20 else "İade tamamlandı."
        _ingest(api, v1, t0 + timedelta(seconds=10 * i), None, reply=reply)
    worker.drain()

    (f,) = _live_regressions(api)
    ev = api.get(f"/findings/{f['id']}")["evidence"]
    assert ev["comparison"] == "drift" and ev["agent_version"] == "1.0.0"
    assert ev["current"]["rate"] == 1.0 and ev["baseline"]["rate"] == 0.0
    # the title follows the evidence: it opened at a lower rate and kept rising
    assert f["title"].endswith("rose from 0% to 100%"), f["title"]
