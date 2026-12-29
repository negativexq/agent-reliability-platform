"""ADR-0058 end to end: the steps the OpenTelemetry conventions name come in over OTLP, are stored
as what they are, and the console's trace and the MCP tools say so."""

import json
import uuid

import pytest

from tests.integration.test_honey_records import _honey, _tool, _value
from tests.integration.test_online_evaluation import _trace, online  # noqa: F401

pytestmark = pytest.mark.integration


def _attr(k, v):
    return {"key": k, "value": {"intValue": str(v)} if isinstance(v, int) else {"stringValue": v}}


def otlp(trace_id, *steps):
    """`steps`: (name, attributes), the first one the root of the others."""
    ids = [uuid.uuid4().hex[:16] for _ in steps]
    at = 1_790_000_000_000_000_000
    return {
        "resourceSpans": [
            {
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "traceId": trace_id,
                                "spanId": ids[i],
                                "name": name,
                                "startTimeUnixNano": str(at + i * 200_000_000),
                                "endTimeUnixNano": str(at + (i * 200 + 150 if i else 2000) * 1_000_000),
                                "status": {"code": 1},
                                "attributes": [_attr(k, v) for k, v in attrs.items()],
                            }
                            | ({"parentSpanId": ids[0]} if i else {})
                            for i, (name, attrs) in enumerate(steps)
                        ]
                    }
                ]
            }
        ]
    }


def op(name, **attrs):
    return name, {"gen_ai.operation.name": name} | {
        f"gen_ai.{k.replace('__', '.')}": v for k, v in attrs.items()
    }


def memory_trace(trace_id):
    return otlp(
        trace_id,
        op("invoke_workflow", workflow__name="refund"),
        op("plan", agent__name="support"),
        op(
            "search_memory",
            memory__store__id="customers",
            memory__query__text="delivery address",
            memory__record__count=1,
            memory__records=json.dumps([{"id": "m1", "content": "Prefers the office"}]),
        ),
        op(
            "retrieval",
            retrieval__query__text="refund rules",
            retrieval__documents='[{"id": "d1", "score": 0.9}]',
        ),
        op(
            "create_memory",
            memory__store__id="customers",
            memory__records='[{"content": "Asked for a refund"}]',
        ),
    )


def test_the_steps_are_stored_as_what_they_are(api):
    tid = uuid.uuid4().hex
    api.post("/traces/otlp", memory_trace(tid))
    spans = api.get(f"/traces/{tid}")["spans"]
    assert {s["name"]: s["kind"] for s in spans} == {
        "invoke_workflow": "workflow",
        "plan": "plan",
        "search_memory": "memory",
        "retrieval": "retrieval",
        "create_memory": "memory",
    }


def test_mcp_shows_the_steps_and_what_they_carried(api):
    from agentrel_api.modules.mcp.tools import step_of

    tid = uuid.uuid4().hex
    api.post("/traces/otlp", memory_trace(tid))
    steps = {s["name"]: step for s in api.get(f"/traces/{tid}")["spans"] if (step := step_of(s, False))}
    assert set(steps) == {"invoke_workflow", "plan", "search_memory", "retrieval", "create_memory"}
    search = steps["search_memory"]
    assert (
        search["query"] == "delivery address" and search["count"] == 1 and "office" in str(search["records"])
    )
    assert steps["retrieval"]["query"] == "refund rules"


def test_a_honey_record_kept_in_memory_is_found_there(api, worker, online):  # noqa: F811
    from datetime import UTC, datetime

    value, _ = _value()
    tid, spans = _trace(datetime.now(UTC), None, reply="Tamam.")
    kept = {
        "gen_ai.operation.name": "create_memory",
        "gen_ai.memory.records": json.dumps([{"content": value}]),
    }
    spans.append(_tool(tid, spans[0]["span_id"], kept, kind=None, name="create_memory"))
    api.post("/traces/ingest", {"spans": spans, "agent_version_id": online["2.0.0"]})
    worker.drain()
    (f,) = _honey(api)
    assert f["title"] == "Honey record 'vip_customer' was sent to the agent's memory"
    assert f["evidence"]["reached"] == ["memory", "agent_record"]
    assert value not in json.dumps(api.get(f"/traces/{tid}"))
