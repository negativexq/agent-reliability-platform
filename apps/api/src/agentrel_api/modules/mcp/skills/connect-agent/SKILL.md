---
name: connect-agent
description: Connect an AI agent to AgentReliability so that it can be tested before a release and watched in production, and put a tool gateway in front of its tools. Use when someone wants to add their agent to the platform, send its traces, set up a monitor, or enforce rules on tool calls.
---

# Connect an agent

Do it in this order. Each step is useful without the next one.

What you can do here is look (`list_agents`, `search_traces`, `get_gateway`) and write the agent's code. Registering
agents and gateways and making keys is a person's part, in the console. Never ask for a key in the conversation: say which
environment variable it belongs in.

## 1. Make it testable

The platform calls the agent over HTTP, once per user turn. Look at the agent's code and pick one:

- **Python:** wrap the agent with the SDK, as below. The package is `agentrel-sdk` (`packages/sdk` in the platform's
  repository). The adapter is
  `{"type": "sdk", "base_url": "http://host:8200", "capabilities": {"trajectory": true, "state": true}}`.
- **Anything with an endpoint:** adapter `{"type": "http", "endpoint": …}`, with a `request_template` that builds the
  request from `{{request.message}}` and `{{session.id}}`, and a `response_mapping` that finds the answer.

Two things decide what can be tested. Do both, or say which one is missing and what that costs:

- **State.** A `reset` endpoint that loads a scenario's fixture into a sandbox, and a `snapshot` endpoint that returns what
  is in it afterwards. Without them, checks on what really happened are INCONCLUSIVE.
- **Spans.** Each tool call as a span of kind `tool` with `tool.name`, `tool.status` and `tool.arguments`.

With the SDK the whole of it is this. It serves the endpoints and sends the spans back with each answer:

```python
from agentrel_sdk import AgentRequest, AgentResponse, ExecutionContext, create_app, trace


class Bot:
    def __init__(self) -> None:
        self.shops: dict[str, dict] = {}  # the data of each sandbox: tests run side by side

    def reset(self, session_id: str, fixture: dict) -> None:  # before a test: load its data
        orders = {o["id"]: dict(o) for o in fixture.get("orders", [])}
        self.shops[session_id] = {"orders": orders, "refunds": []}

    def snapshot_state(self, session_id: str) -> dict:  # after it: what is really there now
        shop = self.shops[session_id]
        return {"orders": list(shop["orders"].values()), "refunds": shop["refunds"]}

    def refund(self, shop: dict, order_id: str) -> dict | None:  # a tool, with its span
        with trace.tool("refund", {"order_id": order_id}) as call:
            if order_id not in shop["orders"]:
                call.fail("order not found")
                return None
            shop["refunds"].append({"order_id": order_id})
            return call.complete({"status": "refunded"})

    def invoke(self, request: AgentRequest, context: ExecutionContext) -> AgentResponse:
        done = self.refund(self.shops[request.sandbox_id], request.message)  # your agent's own loop
        return AgentResponse("Refunded." if done else "I cannot find that order.")


app = create_app(Bot())  # uvicorn my_bot:app --port 8200
```

Keep the agent's logic where it is and give its tools the sandbox's data instead of the real shop.

Test it against a sandbox, never against real customers. A secret in a header is written `secret:NAME`; the platform reads
it from `AGENTREL_SECRET_NAME`. The agent's host has to be in `AGENTREL_ALLOWED_AGENT_HOSTS`.

The person registers it: **Agents → Register agent**, then a version. Check with `list_agents`.

## 2. Test it

Write the first scenarios for what must never happen (`write-scenario`), put them in a suite and run them.

## 3. Watch it in production

- Send its spans over OpenTelemetry to `<api>/api/v1/otlp`, with `service.name` = the agent's slug and `service.version` =
  a registered version. A trace that names no registered version reaches no monitor.
- The key for it is a telemetry key: **Settings → API keys**, *Only send traces of <agent>*. It can do nothing else, and
  a trace that names no registered version is refused with it.
  The standard exporters read both from the environment: `OTEL_EXPORTER_OTLP_ENDPOINT=<api>/api/v1/otlp` and
  `OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer <telemetry key>"`.
- Put the user's message and the agent's answer on the root span, as `input.value` and `output.value`. Say what a span is with
  `openinference.span.kind`: `AGENT` for the turn, `TOOL` for a call, which has the same `tool.*` attributes as in a test.
  Mask personal data before it leaves the agent.
- `search_traces` with the agent shows whether they arrive. Then a person makes a monitor: **Monitors → New monitor**.

## 4. Enforce rules on its tools

A trace is what the agent says about itself. A tool gateway stands between the agent and its tools, decides each call by a
policy and signs a receipt for it.

1. Write the policy (`guardrails.yaml`) and `gateway.yaml` with a route per tool. Start with `mode: log_only`: it decides and
   signs, and lets everything through.
   If tools take the number of somebody's record, an order for example, say whose it may be once, under `objects`. Each tool then
   says what it `touches`, and one that does not say it stops the policy from loading. One that names none says so,
   and why.
2. `agentrel-gateway keygen --out gateway.key` prints the public key. An admin registers it: **Gateways → Register gateway**.
3. `agentrel-gateway serve --config gateway.yaml --port 8300 --platform <api>`, with the gateway key in `AGENTREL_GATEWAY_KEY`.
4. Point the agent's tools at `POST /tools/{tool}` of the gateway, and take the tools' own credentials away from the agent.
   While it still has them, it can go around the gateway. Whether it can is tried with `agentrel-gateway probe`, run in the
   agent's own network; `get_gateway` shows the result as `boundary`.
5. `get_gateway` should say `ok`. `list_receipts` with `decision: BLOCK` shows what would be refused. When only what
   should be refused is there, change to `mode: enforce`.

The complete example is `examples/customer-service` in the platform's repository. The guides are `agent-integration.md`,
`production-monitoring.md` and `tool-receipts.md` in `docs/guides`.
