"""Runs one conversation turn and exports its trace.

uv run python -m openai_agents_refund --version 0.2.0 "ORD-200 siparişimi iade etmek istiyorum"
"""

import argparse
import os

from agents import Runner
from opentelemetry import trace

from openai_agents_refund import agent, telemetry

AGENT = "openai-agents-refund"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("message")
    ap.add_argument("--version", default="0.1.0")
    ap.add_argument("--session", default=None, help="conversation id, so turns are grouped")
    ap.add_argument("--model", default=os.environ.get("OLLAMA_MODEL", "qwen3.5:4b"))
    a = ap.parse_args()

    provider = telemetry.setup(AGENT, a.version)
    refund_agent = agent.build(
        a.version, model=a.model, base_url=os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434")
    )
    tracer = trace.get_tracer(AGENT, tracer_provider=provider)
    # One root span per turn, carrying the user's message and the reply in the keys the
    # platform's output checks read; the SDK's own spans (agent, model and tool calls) nest under it.
    with tracer.start_as_current_span("refund-agent.turn") as turn:
        turn.set_attribute("openinference.span.kind", "AGENT")
        turn.set_attribute("input.value", a.message)
        if a.session:
            turn.set_attribute("session.id", a.session)
        result = Runner.run_sync(refund_agent, a.message)
        reply = str(result.final_output)
        turn.set_attribute("output.value", reply)
        trace_id = format(turn.get_span_context().trace_id, "032x")
    provider.shutdown()  # flush
    print(reply)
    print(f"trace {trace_id}  refunds {agent.REFUNDS}")


if __name__ == "__main__":
    main()
