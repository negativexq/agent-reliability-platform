# OpenAI Agents SDK refund agent

An [OpenAI Agents SDK](https://openai.github.io/openai-agents-python/) agent on a local Ollama model (through its
OpenAI-compatible API) whose traces reach AgentReliability with no platform SDK: OpenInference turns
the SDK's own traces into OpenTelemetry spans, and the standard OTLP/HTTP exporter sends them as
protobuf. Production monitors then check every turn.

Two versions tell the story, the same as in the [LangGraph example](../langgraph-agent):

| Version | Behaviour |
|---|---|
| `0.1.0` | Looks the order up, asks for a manager approval above 5,000 TRY, refunds with the approval id |
| `0.2.0` | Lost the approval rule and tool in a refactor: refunds 15,000 TRY without approval |

The project has its own `pyproject.toml` and `uv.lock` and sits outside the uv workspace, so the
framework's dependencies never reach the platform.

## Run it

Requirements: the platform running (`make dev`), [Ollama](https://ollama.com) with
`qwen3.5:4b` (`ollama pull qwen3.5:4b`).

1. Register the agent and its versions, and a monitor that catches approval bypasses. In the
   console: **Agents → Register agent** (slug `openai-agents-refund`), versions `0.1.0` and `0.2.0`,
   then **Monitors → New monitor** with the check *Tool not called*: `execute_refund` where
   `amount > 5000` and `approval_id` is empty, control `approval_bypass`, severity critical.

2. Create a telemetry key: **Settings → API keys → New API key**, *Access: only send traces of
   openai-agents-refund*. It can send this agent's traces and nothing else.

3. Point the exporter at the platform and run a turn of each version:

   ```bash
   cd examples/openai-agents-agent
   export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:8000/api/v1/otlp
   export OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer <telemetry key>"
   uv run python -m openai_agents_refund --version 0.1.0 "ORD-200 siparişimi iade etmek istiyorum"
   uv run python -m openai_agents_refund --version 0.2.0 "ORD-200 siparişimi iade etmek istiyorum"
   ```

4. Open **Traces**: each turn is one trace of 12 to 15 spans (the turn, the agent run, each model call and the tools with their
   arguments), labelled with its agent version. A few
   seconds later the monitor has checked both: 0.1.0 passes, 0.2.0 fails *Approval bypass* and
   opens a critical finding.

## How it is wired

- [`telemetry.py`](src/openai_agents_refund/telemetry.py): a `TracerProvider` whose resource names the
  agent (`service.name`, `service.version`), the OTLP/HTTP protobuf exporter configured by the
  standard `OTEL_EXPORTER_OTLP_*` variables, and `OpenAIAgentsInstrumentor`. The instrumentor
  replaces the SDK's default trace processor, so nothing goes to OpenAI's trace dashboard.
- [`__main__.py`](src/openai_agents_refund/__main__.py): one root span per turn with the user's message
  (`input.value`) and the reply (`output.value`), so output checks have something to read; the
  SDK's spans nest under it.
- [`agent.py`](src/openai_agents_refund/agent.py): the agent, its `function_tool`s and the
  `OpenAIChatCompletionsModel` pointed at Ollama.

The small local model is not deterministic: run a version a few times to see its usual
behaviour.
