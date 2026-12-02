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
from agents and forwards it to the platform.

## 2. Turn tracing on

| Framework | Instrumentation | Verified here |
|---|---|---|
| LangGraph, LangChain | `openinference-instrumentation-langchain`: `LangChainInstrumentor().instrument(tracer_provider=provider)` | yes: [`examples/langgraph-agent`](../../examples/langgraph-agent) |
| OpenAI Agents SDK | `openinference-instrumentation-openai-agents`: `OpenAIAgentsInstrumentor().instrument(tracer_provider=provider)` | no |
| CrewAI | `openinference-instrumentation-crewai`: `CrewAIInstrumentor().instrument(tracer_provider=provider)` | no |
| LlamaIndex | `openinference-instrumentation-llama-index`: `LlamaIndexInstrumentor().instrument(tracer_provider=provider)` | no |
| PydanticAI | built in: `Agent(..., instrument=True)` writes OpenTelemetry GenAI spans to the global tracer provider | no |
| Anything else | any instrumentation that writes `gen_ai.*` or OpenInference attributes | no |

"No" means the framework writes the same vocabularies the platform reads, but no run against a
real agent of that framework has been checked here yet.

Set the provider up once, before the agent is built:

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
  `output.value` as the result) or GenAI `execute_tool` spans (`gen_ai.tool.name`,
  `gen_ai.tool.call.arguments`). A span with error status is a failed call.
- **Model calls** from OpenInference `LLM` spans and GenAI `chat` spans: the model and token
  counts, priced from Model providers.
- **The agent version** from `service.name` and `service.version`.
- **Completeness:** a trace is checked once every span's parent has arrived and the root has
  ended (see [production monitoring](production-monitoring.md)).

## Known gaps

- LangChain tools with a single argument report it as a bare value (`input.value: "ORD-200"`)
  without its name, so checks on that tool's arguments cannot match a name. Tools with several
  arguments report a JSON object. Tool name and status checks work either way.
- The OTLP endpoint takes traces only, not metrics or logs, and HTTP only (point gRPC exporters
  at a Collector).
- `infra/otel-collector.yaml` follows the Collector's documented configuration but has not
  been run against a Collector here.
