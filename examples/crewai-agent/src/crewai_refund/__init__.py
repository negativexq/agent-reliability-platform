"""A CrewAI refund agent whose traces reach AgentReliability over OTLP.

CrewAI's own usage telemetry and its hosted tracing are turned off here, in the package's
first module, so they are off before any module of this package imports crewai, and the
agent's traces go only where the OTLP exporter points. Do not use `OTEL_SDK_DISABLED` for that:
CrewAI honours it, but so does the OpenTelemetry SDK itself.
"""

import os

os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
os.environ.setdefault("CREWAI_TRACING_ENABLED", "false")
