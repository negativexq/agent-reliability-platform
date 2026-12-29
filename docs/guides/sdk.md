# Python SDK (`agentrel-sdk`)

Expose a Python agent to the platform without writing HTTP glue (ADR-0012). The agent keeps
running in its own process; the platform worker never imports or executes your code.

```python
from agentrel_sdk import AgentRequest, AgentResponse, ExecutionContext, create_app, trace


class OrderAssistant:
    # AgentAdapter
    def invoke(self, request: AgentRequest, context: ExecutionContext) -> AgentResponse:
        with trace.tool("lookup_order", {"order_id": "SIP-1"}) as t:
            order = self.db.get("SIP-1")
            if order is None:
                t.fail("order not found")
            else:
                t.complete(order)
        return AgentResponse(f"Status: {order['status']}")

    # StatefulAgentAdapter (optional): enables state verification
    def reset(self, session_id: str, fixture: dict) -> None: ...
    def snapshot_state(self, session_id: str) -> dict: ...


app = create_app(OrderAssistant())  # Starlette app; run with uvicorn
```

```bash
uv run uvicorn my_agent:app --port 8200
```

Capabilities are derived from what the object implements (`capabilities_of`): `reset` and
`snapshot_state` present ⇒ `state: true`. Nothing is claimed that is not implemented.

`reset` and `snapshot_state` get the id of a sandbox. Keep test data under `request.sandbox_id`
and what a conversation remembers under `request.session_id`: they are equal, except when a
scenario runs [several conversations at once](scenario-yaml.md#several-conversations-at-once)
against one sandbox. An agent on an SDK without `sandbox_id` has to be updated for those.

## Protocol

| Endpoint | Purpose |
|---|---|
| `GET /agentrel/v1/health` | liveness |
| `GET /agentrel/v1/capabilities` | `{protocol, output, trajectory, state, reset}` |
| `POST /agentrel/v1/invoke` | `{message, session_id, sandbox_id, input, config}` → `{output, structured, spans}` |
| `POST /agentrel/v1/sessions/{id}/reset` | `{fixture}` |
| `GET /agentrel/v1/sessions/{id}/state` | state snapshot |

Set `AGENTREL_SDK_TOKEN` in the agent process to require `Authorization: Bearer <token>`;
register the same token on the platform as a secret reference.

## Tracing

- `trace.span(name, kind, **attrs)`: generic span (`llm`, `retrieval`, `memory`, `plan`, `internal`, …); `.set(**attrs)`.
  For `memory` give `**{"gen_ai.operation.name": "search_memory"}` (or `create_memory`, …) too, so that checks know which way it went.
- `trace.tool(name, arguments)`: tool span; call exactly one of `.complete(result)`,
  `.block(reason)` (a guardrail refused, no side effect) or `.fail(reason)`. An exception inside
  the block marks it failed.
- A sub-agent is a span of kind `agent` inside the caller's. Set what it returns; an exception that
  leaves the block is recorded as its error:

  ```python
  with trace.span("shipping-agent", kind="agent") as s:
      parcel = track(order_id)
      s.set(**{"output.value": parcel})
  ```
- `trace.event(name, **attrs)`: event on the current span (e.g. `user_confirmed`).

Spans are parented under the platform's `traceparent`, so they appear in the same trace as the
platform's own spans. They are still agent-reported: state verification is the independent check.

## Personal data

`create_app(adapter, mask=pii_masker())` masks personal data in everything the app sends: the
reply, the structured output, every span (name, attributes, events) and the state snapshot,
also integers that hold an identifier. `pii_masker()` uses the platform's detectors (card
numbers, Turkish national ids, IBANs; `pii_masker(["credit_card", "email"])` to choose) and
needs `pip install 'agentrel-sdk[pii]'`. Any function from text to `(masked text, markers)`
works as a mask.

The platform never receives the raw values, but a leak stays a leak: what was masked travels
as markers (type, masked preview, where), in the span's `agentrel.redactions` and in the
response's `redactions`. The platform keeps the reply's markers on its record of the turn, so
`pii_leak` still fails a reply that repeated a card number, for the right turn.

```python
from agentrel_sdk import create_app
from agentrel_sdk.masking import pii_masker

app = create_app(MyAgent(), mask=pii_masker())
```

Agents instrumented with OpenTelemetry mask their production spans the same way, before export:
see [production monitoring](production-monitoring.md#personal-data). What the platform masks
on its side, and the workspace policy: [personal-data.md](personal-data.md).

## Registering

```json
{"version": "1.0.0", "agent_config": {"variant": "v1"},
 "adapter_config": {"type": "sdk", "base_url": "http://localhost:8200",
                    "capabilities": {"trajectory": true, "state": true}}}
```

The health check additionally compares declared capabilities with what the SDK reports
(`sdk_capability_check`). Reference implementation: `examples/sdk-agent` (order assistant,
versions 1.0.0 and 1.1.0 with a controlled confirmation defect; suite `sdk-regression`).
