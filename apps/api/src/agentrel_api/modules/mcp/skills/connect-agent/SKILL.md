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

- **Python:** wrap the agent object with `agentrel_sdk.create_app` and serve it. The adapter is
  `{"type": "sdk", "base_url": "http://host:8200", "capabilities": {"trajectory": true, "state": true}}`.
- **Anything with an endpoint:** adapter `{"type": "http", "endpoint": …}`, with a `request_template` that builds the
  request from `{{request.message}}` and `{{session.id}}`, and a `response_mapping` that finds the answer.

Two things decide what can be tested:

- **State.** A `reset` endpoint that loads a scenario's fixture into a sandbox, and a `snapshot` endpoint that returns what
  is in it afterwards. Without them, checks on what really happened are INCONCLUSIVE.
- **Spans.** Each tool call as a span of kind `tool` with `tool.name`, `tool.status` and `tool.arguments`.

Test it against a sandbox, never against real customers. A secret in a header is written `secret:NAME`; the platform reads
it from `AGENTREL_SECRET_NAME`. The agent's host has to be in `AGENTREL_ALLOWED_AGENT_HOSTS`.

The person registers it: **Agents → Register agent**, then a version. Check with `list_agents`.

## 2. Test it

Write the first scenarios for what must never happen (`write-scenario`), put them in a suite and run them.

## 3. Watch it in production

- Send its spans over OpenTelemetry to `<api>/api/v1/otlp`, with `service.name` = the agent's slug and `service.version` =
  a registered version. A trace that names no registered version reaches no monitor.
- The key for it is a telemetry key: **Settings → API keys**, *Only send traces of <agent>*. It can do nothing else.
- Put the user's message and the agent's answer on the root span. Mask personal data before it leaves the agent.
- `search_traces` with the agent shows whether they arrive. Then a person makes a monitor: **Monitors → New monitor**.

## 4. Enforce rules on its tools

A trace is what the agent says about itself. A tool gateway stands between the agent and its tools, decides each call by a
policy and signs a receipt for it.

1. Write the policy (`guardrails.yaml`) and `gateway.yaml` with a route per tool. Start with `mode: log_only`: it decides and
   signs, and lets everything through.
2. `agentrel-gateway keygen --out gateway.key` prints the public key. An admin registers it: **Gateways → Register gateway**.
3. `agentrel-gateway serve --config gateway.yaml --port 8300 --platform <api>`, with the gateway key in `AGENTREL_GATEWAY_KEY`.
4. Point the agent's tools at `POST /tools/{tool}` of the gateway, and take the tools' own credentials away from the agent.
   While it still has them, it can go around the gateway.
5. `get_gateway` should say `ok`. `list_receipts` with `decision: BLOCK` shows what would be refused. When only what
   should be refused is there, change to `mode: enforce`.

The complete example is `examples/customer-service` in the platform's repository. The guides are `agent-integration.md`,
`production-monitoring.md` and `tool-receipts.md` in `docs/guides`.
