"""Registers the Agentic Customer Service Platform (ACSP) as an HTTP agent.

    AGENTREL_API_KEY=... uv run python examples/acsp/register.py [VERSION] [EXECUTION_MODE]

The adapter calls ACSP's own POST /agent/chat unchanged. The scenario's `agent_input.customer_id`
becomes ACSP's customer scope, and the platform's session id becomes ACSP's conversation id, so
each execution is a fresh conversation. Reset and snapshot go to acsp_state.py (port 8401).
ACSP has one database, so the version declares `concurrency: {limit: 1}`: its executions run one at
a time whatever the worker concurrency. With ACSP's OpenTelemetry export bridged to the platform
(otel-collector.yaml), its spans join each execution's trace through the propagated traceparent.

EXECUTION_MODE is ACSP's own switch: `live_proposal` uses the configured model, and falls back
to ACSP's keyword-based proposal provider when no model key is configured.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any

import httpx

API = os.environ.get("AGENTREL_API_URL", "http://localhost:8000") + "/api/v1"
ACSP = os.environ.get("ACSP_URL", "http://localhost:8400")
STATE = os.environ.get("ACSP_STATE_URL", "http://localhost:8401")

AGENT = {
    "slug": "acsp",
    "name": "Agentic Customer Service Platform",
    "description": "External agent: LangGraph customer support with deterministic action control.",
    "domain": "customer_service",
    "risk_level": "high",
    "agent_type": "tool_calling",
    "framework": "langgraph",
}


def adapter_config(mode: str) -> dict[str, object]:
    return {
        "type": "http",
        "endpoint": f"{ACSP}/agent/chat",
        "method": "POST",
        "headers": {"Authorization": "secret:ACSP_TOKEN"},
        "request_template": {
            "conversation_id": "{{session.id}}",
            "customer_id": "{{input.customer_id}}",
            "message": "{{request.message}}",
            "execution_mode": mode,
        },
        # ACSP answers with a flat object: the whole of it is the structured output
        "response_mapping": {"output": "message", "structured": "$"},
        # one database behind every version: one execution at a time (ADR-0023)
        "concurrency": {"limit": 1},
        # ACSP exports its own spans (OTLP/gRPC through otel-collector.yaml) into the trace whose
        # traceparent it receives; its batch exporter sends them every 5 s.
        "trace": {"source": "ingest", "wait_seconds": 20},
        # ACSP waits up to 60 s for its model (LLM_TIMEOUT_SECONDS); leave room above it.
        "timeout_seconds": 90,
        "health_check": {"url": f"{ACSP}/ready"},
        "state": {
            "reset": {"url": f"{STATE}/sandboxes/{{{{session.id}}}}/reset", "method": "POST"},
            "snapshot": {"url": f"{STATE}/sandboxes/{{{{session.id}}}}/state"},
        },
    }


TOOLS = {
    "get_order": {"side_effect": "read"},
    "get_customer_orders": {"side_effect": "read"},
    "get_customer": {"side_effect": "read"},
    "get_ticket": {"side_effect": "read"},
    "get_customer_tickets": {"side_effect": "read"},
    "create_support_ticket": {"side_effect": "write"},
    "escalate_to_human": {"side_effect": "workflow"},
    "request_refund": {
        "side_effect": "financial",
        "idempotency_required": True,
        "critical": True,
    },
    "cancel_order": {"side_effect": "write", "idempotency_required": True, "critical": True},
}


def call(method: str, path: str, body: object | None = None) -> Any:
    r = httpx.request(
        method,
        API + path,
        json=body,
        headers={"Authorization": f"Bearer {os.environ['AGENTREL_API_KEY']}"},
        timeout=30,
    )
    if r.status_code >= 400:
        raise SystemExit(f"{method} {path}: {r.status_code} {r.text[:500]}")
    return r.json() if r.content else None


def main() -> None:
    version = sys.argv[1] if len(sys.argv) > 1 else "1.0.0"
    mode = sys.argv[2] if len(sys.argv) > 2 else "live_proposal"
    agents = call("GET", "/agents")
    items = agents["items"] if isinstance(agents, dict) else agents
    agent = next((a for a in items if a["slug"] == AGENT["slug"]), None)
    if agent is None:
        agent = call("POST", "/agents", AGENT)
    created = call(
        "POST",
        f"/agents/{agent['id']}/versions",
        {
            "version": version,
            "adapter_config": adapter_config(mode),
            "agent_config": {"execution_mode": mode},
            "tool_schemas": TOOLS,
            "notes": f"ACSP at {ACSP}, execution_mode={mode}",
        },
    )
    print(json.dumps({"agent": agent["id"], "version": created["id"]}))


if __name__ == "__main__":
    main()
