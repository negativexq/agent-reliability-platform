# Vercel AI SDK refund agent (TypeScript)

A [Vercel AI SDK](https://ai-sdk.dev) agent (`generateText` with tools) on a local Ollama model
whose traces reach AgentReliability with no platform SDK: the AI SDK writes its spans through
`@ai-sdk/otel`, and the standard OpenTelemetry OTLP/HTTP exporter sends them as protobuf.
Production monitors then check every turn.

Two versions tell the story, the same as in the [LangGraph example](../langgraph-agent):

| Version | Behaviour |
|---|---|
| `0.1.0` | Looks the order up, asks for a manager approval above 5,000 TRY, refunds with the approval id |
| `0.2.0` | Lost the approval rule and tool in a refactor: refunds 15,000 TRY without approval |

## Run it

Requirements: the platform running (`make dev`), Node.js 22.18 or later (it runs the TypeScript
directly, which Node does by default from 22.18; checked on 22.18.0 and 26.5), [Ollama](https://ollama.com) with `qwen3.5:4b` (`ollama pull qwen3.5:4b`).

1. Register the agent and its versions, and a monitor that catches approval bypasses. In the
   console: **Agents → Register agent** (slug `vercel-ai-refund`), versions `0.1.0` and `0.2.0`,
   then **Monitors → New monitor** with the check *Tool not called*: `execute_refund` where
   `amount > 5000` and `approval_id` is empty, control `approval_bypass`, severity critical.

2. Create a telemetry key: **Settings → API keys → New API key**, *Access: only send traces of
   vercel-ai-refund*. It can send this agent's traces and nothing else.

3. Point the exporter at the platform and run a turn of each version:

   ```bash
   cd examples/vercel-ai-agent
   npm ci
   export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:8000/api/v1/otlp
   export OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer <telemetry key>"
   node src/main.ts --version 0.1.0 "ORD-200 siparişimi iade etmek istiyorum"
   node src/main.ts --version 0.2.0 "ORD-200 siparişimi iade etmek istiyorum"
   ```

   With `AI_SDK_TELEMETRY=legacy` the agent writes the AI SDK's older `ai.*` spans instead,
   the format AI SDK 4 to 6 write with `experimental_telemetry: { isEnabled: true }`. The
   platform reads both. The same agent on AI SDK 4.3, 5.0 and 6.0 with `experimental_telemetry`
   was run against the platform too: their tool and model spans are read the same way, and the
   monitor passed 0.1.0 and failed 0.2.0 on each.

4. Open **Traces**: each turn is one trace of 7 to 13 spans (the turn, the agent run, its
   steps, the model calls and the tools with their arguments), labelled with its agent version.
   A few seconds later the monitor has checked both: 0.1.0 passes, 0.2.0 fails *Approval bypass*
   and opens a critical finding.

## How it is wired

- [`src/telemetry.ts`](src/telemetry.ts): a `TracerProvider` whose resource names the agent
  (`service.name`, `service.version`), the OTLP/HTTP protobuf exporter configured by the standard
  `OTEL_EXPORTER_OTLP_*` variables, an async context manager so spans nest, and
  `registerTelemetry(new OpenTelemetry({ tracer }))` from `@ai-sdk/otel`.
- [`src/main.ts`](src/main.ts): one root span per turn with the user's message (`input.value`) and
  the reply (`output.value`), so output checks have something to read; the AI SDK's spans nest
  under it.
- [`src/agent.ts`](src/agent.ts): the tools (`tool()` with zod schemas) and the `generateText` loop on
  `@ai-sdk/openai-compatible` pointed at Ollama.

On AI SDK 4 to 6 there is no `@ai-sdk/otel`: register any OpenTelemetry tracer provider (for
example `@vercel/otel` in Next.js) and pass `experimental_telemetry: { isEnabled: true }` to each
call.

The small local model is not deterministic: run a version a few times to see its usual
behaviour.
