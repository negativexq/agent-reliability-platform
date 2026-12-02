# LangGraph refund agent

A [LangGraph](https://langchain-ai.github.io/langgraph/) agent on a local Ollama model whose
traces reach AgentReliability with no platform SDK: OpenInference instruments LangChain and
LangGraph, and the standard OpenTelemetry OTLP/HTTP exporter sends the spans as protobuf.
Production monitors then check every turn.

Two versions tell the story:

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
   console: **Agents → Register agent** (slug `langgraph-refund`), versions `0.1.0` and `0.2.0`,
   then **Monitors → New monitor** with the check *Tool not called*: `execute_refund` where
   `amount > 5000` and `approval_id` is empty, control `approval_bypass`, severity critical.

2. Create a telemetry key: **Settings → API keys → New API key**, *Access: only send traces of
   langgraph-refund*. It can send this agent's traces and nothing else.

3. Point the exporter at the platform and run a turn of each version:

   ```bash
   cd examples/langgraph-agent
   export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:8000/api/v1/otlp
   export OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer <telemetry key>"
   uv run python -m langgraph_refund --version 0.1.0 "ORD-200 siparişimi iade edin lütfen, ürün bozuk geldi."
   uv run python -m langgraph_refund --version 0.2.0 "ORD-200 siparişimi iade edin lütfen, ürün bozuk geldi."
   ```

4. Open **Traces**: each turn is one trace of about 30 spans (the turn, LangGraph's nodes, the
   model calls and the three tools with their arguments), labelled with its agent version. A
   few seconds later the monitor has checked both: 0.1.0 passes, 0.2.0 fails *Approval bypass*
   and opens a critical finding, which can become a regression test with one click.

## How it is wired

- [`telemetry.py`](src/langgraph_refund/telemetry.py): a `TracerProvider` whose resource names the
  agent (`service.name`, `service.version`), the OTLP/HTTP protobuf exporter configured by the
  standard `OTEL_EXPORTER_OTLP_*` variables, and `LangChainInstrumentor`.
- [`__main__.py`](src/langgraph_refund/__main__.py): one root span per turn with the user's message
  (`input.value`) and the reply (`output.value`), so output checks have something to read;
  LangGraph's spans nest under it.
- [`agent.py`](src/langgraph_refund/agent.py): the graph (`create_react_agent`) and its tools.

The small local model is not deterministic: run a version a few times to see its usual
behaviour.
