# Agents built on frameworks

An agent built on LangGraph, the OpenAI Agents SDK, CrewAI, PydanticAI or LlamaIndex reaches the
platform through OpenTelemetry: no AgentReliability SDK, no code change beyond turning tracing
on. The platform reads the two vocabularies these frameworks write, the
[OpenTelemetry GenAI conventions](https://opentelemetry.io/docs/specs/semconv/gen-ai/) and
[OpenInference](https://github.com/Arize-ai/openinference), and turns their spans into model
calls, tool calls with arguments, and agent steps that checks can read.

This page is about **production traces**, which monitors check. To run scenario suites against an
agent, expose it over HTTP as in [agent integration](agent-integration.md).

## 1. Send traces

The platform speaks OTLP/HTTP, protobuf or JSON, optionally gzipped. OpenTelemetry exporters
reach it with the standard environment variables, either directly or through a Collector:

```bash
export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:8000/api/v1/otlp   # exporters add /v1/traces
export OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer <telemetry key>"
export OTEL_EXPORTER_OTLP_COMPRESSION=gzip                                # optional
```

Name the agent and its version on the resource, with the agent's slug and a registered version:

```python
Resource.create({"service.name": "langgraph-refund", "service.version": "0.2.0"})
```

Use a **telemetry key** (Settings → API keys, *only send traces of <agent>*). It sends that
agent's traces and can do nothing else.

For a Collector, [`infra/otel-collector.yaml`](../../infra/otel-collector.yaml) receives OTLP
over gRPC (4317) or HTTP (4318) from agents and forwards it to the platform. Agents whose
exporter speaks gRPC go through it:

```bash
docker run -p 4317:4317 -p 4318:4318 \
  -v $PWD/infra/otel-collector.yaml:/etc/otelcol/config.yaml:ro \
  -e AGENTREL_OTLP_ENDPOINT=http://host.docker.internal:8000/api/v1/otlp \
  -e AGENTREL_TELEMETRY_KEY \
  otel/opentelemetry-collector-contrib --config=/etc/otelcol/config.yaml
```

## 2. Turn tracing on

| Framework | Instrumentation | Verified here |
|---|---|---|
| LangGraph, LangChain | `openinference-instrumentation-langchain`: `LangChainInstrumentor().instrument(tracer_provider=provider)` | yes: [`examples/langgraph-agent`](../../examples/langgraph-agent) |
| OpenAI Agents SDK | `openinference-instrumentation-openai-agents`: `OpenAIAgentsInstrumentor().instrument(tracer_provider=provider)` (replaces the SDK's default trace processor, so nothing goes to OpenAI) | yes: [`examples/openai-agents-agent`](../../examples/openai-agents-agent) |
| PydanticAI | built in, OpenTelemetry GenAI spans: `Agent(..., capabilities=[Instrumentation(settings=InstrumentationSettings(tracer_provider=provider))])`; older releases take `instrument=InstrumentationSettings(...)` | yes: [`examples/pydantic-ai-agent`](../../examples/pydantic-ai-agent) |
| CrewAI | `openinference-instrumentation-crewai`: `CrewAIInstrumentor().instrument(tracer_provider=provider, use_event_listener=True)`; without the event listener there are no model call spans. Set `CREWAI_DISABLE_TELEMETRY=true` and `CREWAI_TRACING_ENABLED=false` to keep CrewAI's own telemetry off | yes: [`examples/crewai-agent`](../../examples/crewai-agent) |
| Vercel AI SDK (TypeScript) | AI SDK 7: `registerTelemetry(new OpenTelemetry({ tracer }))` from `@ai-sdk/otel` (GenAI spans; `LegacyOpenTelemetry` writes the older `ai.*` spans). AI SDK 4 to 6: `experimental_telemetry: { isEnabled: true }` on each call, `ai.*` spans. The platform reads both formats | yes: AI SDK 7 in both formats, 4.3, 5.0 and 6.0 with `experimental_telemetry`; [`examples/vercel-ai-agent`](../../examples/vercel-ai-agent) |
| LlamaIndex | `openinference-instrumentation-llama-index`: `LlamaIndexInstrumentor().instrument(tracer_provider=provider)` | no |
| Anything else | any instrumentation that writes `gen_ai.*` or OpenInference attributes | no |

"Yes" means the example ran against the platform on a local model (qwen3.5:4b): tool calls
arrived with named arguments, model calls with token counts, and the same `approval_bypass`
monitor passed version 0.1.0 and failed version 0.2.0 of each. "No" means the framework writes
the same vocabularies, but no run against a real agent of that framework has been checked here.

### Several agents

The examples in the table have one agent each. How agents that work together show up in a trace was checked with real
output of four frameworks (December 2026, a scripted model): one agent as a tool of another, and, where the framework has it, a hand-over
of the conversation.

| Framework | What it writes | How the platform reads it |
|---|---|---|
| LangGraph 1.2 | the graph under its name, a step called `agent` in it, and the graph again inside a node | the graph is the agent, the step is not, and the second one is the same agent. Give each graph a `name`: without one the agent has none |
| OpenAI Agents SDK 0.26 | a span "Agent workflow" around the agents | not an agent |
| PydanticAI | `invoke_agent` spans with the agent's name | as they are |
| CrewAI | a span `<role>.<task>.execute` for each agent, below the coworker's delegation | the agents, by role |

[`examples/two-agents`](../../examples/two-agents) runs two of them as two programs that write to one trace. What to pass on is under
[agents that call other agents](agent-integration.md#agents-that-call-other-agents).

Set the provider up once, before the agent is built (Python shown; the
[Vercel AI SDK example](../../examples/vercel-ai-agent/src/telemetry.ts) does the same in
TypeScript with `@opentelemetry/sdk-trace` and `@opentelemetry/exporter-trace-otlp-proto`):

```python
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

provider = TracerProvider(resource=Resource.create({"service.name": "my-agent", "service.version": "1.0.0"}))
provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
trace.set_tracer_provider(provider)
```

## 3. Give each turn a root span

Output checks read the user's message and the agent's reply from the root span. Frameworks put
them in framework-specific shapes (message lists, state dicts), so wrap each turn:

```python
tracer = trace.get_tracer("my-agent")
with tracer.start_as_current_span("agent.turn") as turn:
    turn.set_attribute("openinference.span.kind", "AGENT")
    turn.set_attribute("input.value", user_message)
    turn.set_attribute("session.id", conversation_id)  # groups the turns of a conversation
    reply = run_agent(user_message)
    turn.set_attribute("output.value", reply)
```

Without a reply on the root span, output checks are INCONCLUSIVE; tool checks still run.

## What the platform reads

- **Tool calls** from OpenInference `TOOL` spans (`tool.name`, `input.value` as the arguments,
  `output.value` as the result), GenAI `execute_tool` spans (`gen_ai.tool.name`,
  `gen_ai.tool.call.arguments`) or AI SDK `ai.toolCall` spans (`ai.toolCall.name`,
  `ai.toolCall.args`). A span with error status is a failed call.
- **Model calls** from OpenInference `LLM` spans, GenAI `chat` spans and AI SDK
  `ai.*.doGenerate` / `ai.*.doStream` spans: the model and token counts, priced from Model
  providers. Totals count model calls only, so an agent run that repeats its calls' tokens
  (`invoke_agent`, `ai.generateText`) is not counted twice.
- **The agent version** from `service.name` and `service.version`.
- **Completeness:** a trace is checked once every span's parent has arrived and the root has
  ended (see [production monitoring](production-monitoring.md)).

## Known gaps

- The LangChain instrumentation marks everything with "agent" in its name as an agent, a tool called `contact_agent` too. The platform
  reads it as the tool call it is.
- LangChain tools with a single argument report it as a bare value (`input.value: "ORD-200"`)
  without its name, so checks on that tool's arguments cannot match a name. Tools with several
  arguments report a JSON object. Tool name and status checks work either way.
- The OTLP endpoint takes traces only, not metrics or logs, and HTTP only. gRPC exporters go
  through the Collector; that path was checked with otelcol-contrib 0.166.0.
- Models fill optional arguments they have no value for in their own way (`"None"`, `""`) and
  may send numbers as strings. `where` filters read both as a model means them
  ([evaluators](evaluators.md)); a check written against exact values elsewhere should allow
  for it.
