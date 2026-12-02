"""OpenTelemetry for the agent: OpenInference instruments CrewAI (crew, agent, task, model and tool
spans), and the standard OTLP/HTTP protobuf exporter sends them. Where they go comes from the
usual environment variables, so the same code works with a Collector or straight to the platform:

    OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:8000/api/v1/otlp
    OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer <telemetry key>"

CrewAI's own telemetry is turned off in the package's `__init__`, before crewai is imported.

The resource names the agent and its version (`service.name`, `service.version`): that is how
the platform knows which registered agent version produced a trace, and which monitors check it.
"""

from openinference.instrumentation.crewai import CrewAIInstrumentor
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
    # the event listener also records model calls (LLM spans), which the method wrappers miss
    CrewAIInstrumentor().instrument(tracer_provider=provider, use_event_listener=True)
    return provider
