"""OpenTelemetry for the agent. PydanticAI writes OpenTelemetry GenAI spans itself
(the agent's `Instrumentation` capability), so no instrumentation package is
needed; the standard OTLP/HTTP protobuf exporter sends them. Where they go comes from the usual
environment variables, so the same code works with a Collector or straight to the platform:

    OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:8000/api/v1/otlp
    OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer <telemetry key>"

The resource names the agent and its version (`service.name`, `service.version`): that is how
the platform knows which registered agent version produced a trace, and which monitors check it.
"""

from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor


def setup(agent: str, version: str, environment: str = "production") -> TracerProvider:
    provider = TracerProvider(
        resource=Resource.create(
            {"service.name": agent, "service.version": version, "deployment.environment": environment}
        )
    )
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    return provider
