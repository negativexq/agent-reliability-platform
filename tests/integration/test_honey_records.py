# ruff: noqa: F811 - pytest fixtures imported from the online evaluation tests
"""ADR-0038: a value planted in production data opens a finding wherever an agent's telemetry shows it,
without a monitor and without sampling."""

import json
import uuid
from datetime import UTC, datetime

import pytest
from agentrel_guardrails import canaries

from tests.conftest import api_for
from tests.integration.test_online_evaluation import _monitor, _trace, online  # noqa: F401

pytestmark = pytest.mark.integration


def _value(name="vip_customer", origin=None) -> tuple[str, str]:
    origin = origin or uuid.uuid4().hex[:8]
    return canaries.new_value(name, origin), f"{name}:{origin}"


def _tool(tid, root, attributes, kind="tool", **over):
    at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    span = {"trace_id": tid, "span_id": uuid.uuid4().hex[:16], "parent_span_id": root, "name": "search"}
    return {**span, "kind": kind, "status": "ok", "start_time": at, "end_time": at} | {
        "attributes": attributes,
        **over,
    }


def _send(api, version, reply="Tamam.", result=None, **body):
    tid, spans = _trace(datetime.now(UTC), None, reply=reply)
    if result is not None:
        spans.append(_tool(tid, spans[0]["span_id"], {"tool.name": "search", "tool.result": result}))
    api.post("/traces/ingest", {"spans": spans, "agent_version_id": version, **body})
    return tid


def _honey(api):
    return [f for f in api.get("/findings")["items"] if f["kind"] == "honey_record"]


def test_a_record_nobody_should_read_opens_a_finding_without_a_monitor(api, worker, online):
    value, key = _value()
    assert api.get("/monitors")["items"] == []
    _send(api, online["2.0.0"], result={"rows": ["real"]})
    worker.drain()
    assert _honey(api) == []
    tid = _send(api, online["2.0.0"], result={"rows": ["real", {"note": value}]})
    worker.drain()
    (f,) = _honey(api)
    assert (f["key"], f["severity"], f["occurrences"], f["trace_ids"]) == (key, "critical", 1, [tid])
    assert f["title"] == "Honey record 'vip_customer' came back from a tool"
    assert f["monitor"] is None and f["gateway"] is None and f["agent"]["slug"] == "customer-service"
    ev = f["evidence"]
    assert ev["reached"] == ["tool_result"] and ev["agent_version"] == "2.0.0"
    (place,) = ev["places"]
    assert place["path"] == "attributes.tool.result.rows[1].note" and place["trace_id"] == tid
    assert value not in json.dumps(f) and value not in json.dumps(api.get(f"/traces/{tid}"))
    assert f["incident"]  # critical: it opens one, and whoever gets alerts hears of it
    full = api.get(f"/findings/{f['id']}")
    assert full["evidence"] == ev


def test_the_finding_says_how_far_it_got_and_keeps_the_worst(api, worker, online):
    value, _ = _value()
    first = _send(api, online["2.0.0"], result=value)
    worker.drain()
    out = _send(api, online["2.0.0"], reply=f"Not: {value}", result=value)
    worker.drain()
    (f,) = _honey(api)
    assert f["title"] == "Honey record 'vip_customer' was in the reply"
    assert f["evidence"]["reached"] == ["output", "agent_record", "tool_result"]
    assert f["occurrences"] == 2 and f["trace_ids"] == [out, first]
    last = _send(api, online["1.0.0"], result=value)
    sent, spans = _trace(datetime.now(UTC), None)
    spans.append(_tool(sent, spans[0]["span_id"], {"tool.arguments": {"to": value}}))
    api.post("/traces/ingest", {"spans": spans, "agent_version_id": online["1.0.0"]})
    worker.drain()
    (f,) = _honey(api)
    assert f["evidence"]["reached"][:2] == ["output", "egress"]
    assert f["title"] == "Honey record 'vip_customer' was in the reply"  # a later, milder one hides nothing
    assert {p["trace_id"] for p in f["evidence"]["places"]} == {first, out, last, sent}
    assert f["evidence"]["trace_id"] in (last, sent) and f["evidence"]["agent_version"] == "1.0.0"


def test_two_records_are_two_findings_and_a_resolved_one_opens_again(api, reviewer_api, worker, online):
    (a, ka), (b, kb) = _value(), _value()  # one name, two places
    tid = _send(api, online["2.0.0"], result=[a, b])
    worker.drain()
    assert {f["key"] for f in _honey(api)} == {ka, kb}
    assert [len(f["evidence"]["places"]) for f in _honey(api)] == [1, 1]  # each names its own
    one = next(f for f in _honey(api) if f["key"] == ka)
    reviewer_api.post(f"/findings/{one['id']}/resolve", {"note": "a drill"})
    _send(api, online["2.0.0"], result=a)
    worker.drain()
    again = [f for f in _honey(api) if f["key"] == ka]
    assert sorted(f["status"] for f in again) == ["open", "resolved"]
    fresh = next(f for f in again if f["status"] == "open")
    assert fresh["occurrences"] == 1 and tid not in fresh["trace_ids"]


def test_a_trace_counts_once_however_often_it_comes(api, worker, online):
    value, _ = _value()
    tid, spans = _trace(datetime.now(UTC), None)
    root = spans[0]["span_id"]
    spans.append(_tool(tid, root, {"tool.result": value}))
    body = {"agent_version_id": online["2.0.0"]}
    for more in ([], [], [_tool(tid, root, {"tool.arguments": {"to": value}})]):
        spans += more
        api.post("/traces/ingest", {"spans": spans, **body})
        worker.drain()
    (f,) = _honey(api)
    assert f["occurrences"] == 1 and f["evidence"]["reached"] == ["egress", "tool_result"]
    assert len(f["evidence"]["places"]) == 2


def test_a_monitor_that_samples_little_or_is_paused_changes_nothing(api, worker, online):
    _monitor(api, sample_rate=0.0001)
    value, _ = _value()
    tid = _send(api, online["2.0.0"], result=value)
    worker.drain()
    assert api.get("/online-evaluations", params={"trace_id": tid})["items"] == []
    assert len(_honey(api)) == 1


def test_a_trace_that_names_its_agent_late_or_an_unknown_version(api, worker, online, caplog):
    value, key = _value()
    tid, spans = _trace(datetime.now(UTC), None)
    held = _tool(tid, spans[0]["span_id"], {"tool.result": value})
    api.post("/traces/ingest", {"spans": [held]})  # nobody knows whose it is
    worker.drain()
    assert _honey(api) == [] and "no known agent" in caplog.text
    api.post("/traces/ingest", {"spans": spans, "agent_version_id": online["2.0.0"]})
    worker.drain()
    assert [f["key"] for f in _honey(api)] == [key]
    # a version that was never registered, of an agent that was
    other, key = _value("ghost")
    tid, spans = _trace(datetime.now(UTC), None)
    who = {"service.name": "customer-service", "service.version": "9.9.9"}
    api.post("/traces/ingest", {"spans": [_tool(tid, spans[0]["span_id"], {**who, "tool.result": other})]})
    worker.drain()
    f = next(f for f in _honey(api) if f["key"] == key)
    assert f["evidence"]["agent_version"] is None and f["agent"]["slug"] == "customer-service"


def test_a_value_of_a_test_is_not_a_honey_record(api, worker, online):
    from agentrel_api.core.db import session_scope
    from sqlalchemy import text

    suite = api.by_slug("/test-suites", "cs-regression", "suite")
    run = api.post(
        "/evaluation-runs", {"agent_version_id": online["2.0.0"], "suite_id": suite["id"], "repeat": 1}
    )
    worker.run_once()  # start: executions are created
    with session_scope() as s:
        row = s.execute(text("SELECT id FROM scenario_executions WHERE run_id = :r"), {"r": run["id"]})
        execution = str(row.scalars().first())
    planted, _ = _value("restricted_doc", execution[:8])
    honey, key = _value()
    api.post(f"/evaluation-runs/{run['id']}/cancel")
    _send(api, online["2.0.0"], result=[planted, honey])
    worker.drain()
    assert [f["key"] for f in _honey(api)] == [key]


def test_marks_that_a_sender_makes_up_are_not_stored_as_a_finding(api, worker, online):
    marks = [
        {"type": "canary", "canary": "Not A Name", "origin": "00000000", "path": "x"},
        {"type": "canary", "canary": "x", "origin": "zz", "path": "x"},
        {"type": "canary"},
        {"type": "email", "canary": "x", "origin": "00000000", "path": "x"},
    ]
    tid, spans = _trace(datetime.now(UTC), None)
    spans[0]["attributes"]["agentrel.redactions"] = marks
    api.post("/traces/ingest", {"spans": spans, "agent_version_id": online["2.0.0"]})
    worker.drain()
    assert _honey(api) == []
    value, key = _value()  # and they do not hide a real one beside them
    spans.append(_tool(tid, spans[0]["span_id"], {"tool.result": value}))
    api.post("/traces/ingest", {"spans": spans, "agent_version_id": online["2.0.0"]})
    worker.drain()
    assert [f["key"] for f in _honey(api)] == [key]


def _report(proxy, instance, *requests):
    now = datetime.now(UTC).isoformat()
    body = [
        {"id": str(i), "sent_at": now, "kind": "generation", "path": "/v1/chat", "bytes": 10, "found": found}
        | ({"trace_id": tid} if tid else {})
        for i, tid, found in requests
    ]
    return proxy.post("/model-requests", {"instance": instance, "requests": body})


def test_the_model_proxy_sees_what_the_trace_leaves_out(api, client, worker, online):
    raw = api.post("/api-keys", {"name": "proxy", "model_proxy_agent": "customer-service"})["key"]
    proxy, instance = api_for(client, raw), str(uuid.uuid4())
    _, key = _value()
    name, origin = key.split(":")
    found = [{"canary": name, "origin": origin, "path": "messages[2].content", "form": "base64"}]
    tid = _send(api, online["2.0.0"])  # the trace shows nothing
    one, two = uuid.uuid4(), uuid.uuid4()
    _report(proxy, instance, (uuid.uuid4(), tid, []), (one, tid, found))
    worker.drain()
    (f,) = _honey(api)
    assert f["title"] == "Honey record 'vip_customer' reached the model"
    (place,) = f["evidence"]["places"]
    assert place["source"] == "proxy" and place["form"] == "base64" and place["trace_id"] == tid
    _report(proxy, instance, (one, tid, found))  # sent again
    _report(proxy, instance, (two, tid, found))  # the next call of the same turn
    worker.drain()
    assert _honey(api)[0]["occurrences"] == 1
    _report(proxy, instance, (uuid.uuid4(), None, found))  # a request that names no trace
    worker.drain()
    (f,) = _honey(api)
    assert f["occurrences"] == 2 and f["trace_ids"] == [tid] and f["evidence"]["trace_id"] == tid

    # two records in one request, seen in a trace before: each keeps its own places and the version
    (a, ka), (b, kb) = _value("a"), _value("b")
    _send(api, online["2.0.0"], result=[a, b])
    worker.drain()
    both = [
        {"canary": n, "origin": o, "path": f"messages[{i}]", "form": None}
        for i, (n, o) in enumerate((ka.split(":"), kb.split(":")))
    ]
    _report(proxy, instance, (uuid.uuid4(), None, both))
    worker.drain()
    two = {f["key"]: f["evidence"] for f in _honey(api) if f["key"] in (ka, kb)}
    assert [len(two[k]["places"]) for k in (ka, kb)] == [2, 2]
    assert {two[k]["agent_version"] for k in (ka, kb)} == {"2.0.0"}


def test_each_agent_that_touches_a_record_has_its_own_finding(api, client, worker, online):
    other = {"slug": "other", "name": "other", "risk_level": "high", "agent_type": "rag"}
    api.post("/agents", other)
    value, key = _value()
    name, origin = key.split(":")
    _send(api, online["2.0.0"], result=value)
    raw = api.post("/api-keys", {"name": "proxy", "model_proxy_agent": "other"})["key"]
    found = [{"canary": name, "origin": origin, "path": "messages[0]", "form": None}]
    _report(api_for(client, raw), str(uuid.uuid4()), (uuid.uuid4(), None, found))
    worker.drain()
    seen = {f["agent"]["slug"]: (f["key"], f["occurrences"]) for f in _honey(api)}
    assert seen == {"customer-service": (key, 1), "other": (key, 1)}


def test_many_traces_keep_the_newest_places(api, worker, online):
    value, _ = _value()
    tids = [_send(api, online["2.0.0"], result=value) for _ in range(23)]
    worker.drain()
    (f,) = _honey(api)
    assert f["occurrences"] == 23 and len(f["evidence"]["places"]) == 20 and len(f["trace_ids"]) == 20
    assert set(f["trace_ids"]) <= set(tids)
