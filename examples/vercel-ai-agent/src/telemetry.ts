/**
 * OpenTelemetry for the agent. The AI SDK writes its spans through a telemetry integration from
 * `@ai-sdk/otel`, and the standard OTLP/HTTP protobuf exporter sends them. Where they go comes
 * from the usual environment variables, so the same code works with a Collector or straight to
 * the platform:
 *
 *   OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:8000/api/v1/otlp
 *   OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer <telemetry key>"
 *
 * `OpenTelemetry` writes OpenTelemetry GenAI spans (`invoke_agent`, `chat`, `execute_tool`);
 * `LegacyOpenTelemetry` writes the `ai.*` spans that AI SDK 4 to 6 wrote with
 * `experimental_telemetry`. The platform reads both: AI_SDK_TELEMETRY=legacy picks the second.
 *
 * The resource names the agent and its version (`service.name`, `service.version`): that is how
 * the platform knows which registered agent version produced a trace, and which monitors check it.
 */

import { LegacyOpenTelemetry, OpenTelemetry } from '@ai-sdk/otel';
import { context, trace } from '@opentelemetry/api';
import { AsyncLocalStorageContextManager } from '@opentelemetry/context-async-hooks';
import { OTLPTraceExporter } from '@opentelemetry/exporter-trace-otlp-proto';
import { resourceFromAttributes } from '@opentelemetry/resources';
import { BatchSpanProcessor, TracerProvider } from '@opentelemetry/sdk-trace';
import { registerTelemetry } from 'ai';

export function setup(agent: string, version: string, environment = 'production'): TracerProvider {
  context.setGlobalContextManager(new AsyncLocalStorageContextManager().enable());
  const provider = new TracerProvider({
    resource: resourceFromAttributes({
      'service.name': agent,
      'service.version': version,
      'deployment.environment': environment,
    }),
    spanProcessors: [new BatchSpanProcessor({ exporter: new OTLPTraceExporter() })],
  });
  trace.setGlobalTracerProvider(provider);
  const tracer = provider.getTracer('ai');
  registerTelemetry(
    process.env.AI_SDK_TELEMETRY === 'legacy'
      ? new LegacyOpenTelemetry({ tracer })
      : new OpenTelemetry({ tracer }),
  );
  return provider;
}
