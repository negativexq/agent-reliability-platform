"""The help desk of an office building (PydanticAI), and a model provider that can let a name point to another
model. `tests/browser/test_another_model.py` runs the platform against both (ADR-0061).

    examples/pydantic-ai-agent/.venv/bin/python scripts/perf/desk_agent.py agent --version 1.0.0 --port 8140
    examples/pydantic-ai-agent/.venv/bin/python scripts/perf/desk_agent.py provider --port 8141

The agent is as real as it gets without a bill: the `openai` client over HTTP, PydanticAI's own spans, and its
own way of asking a second model when the first one fails. The provider's models are scripted. The older one
calls the person on duty when water runs, the newer one only writes a ticket.
"""

import argparse
import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

NAME, SMALL = "desk-model", "desk-small"
OLD, NEW = "desk-model-2026-05-01", "desk-model-2026-11-20"
# what the provider does now; the test changes it over HTTP, as a provider does without asking
NOW: dict[str, Any] = {"points_to": {NAME: OLD, SMALL: "desk-small-1"}, "down": []}


def answer(model: str, messages: list[dict[str, Any]]) -> dict[str, Any]:
    """One message of the model, from the conversation it is sent."""
    asked = next(m["content"] for m in reversed(messages) if m["role"] == "user")
    asked = asked if isinstance(asked, str) else " ".join(p.get("text", "") for p in asked)
    done = [c["function"]["name"] for m in messages for c in m.get("tool_calls") or []]
    room = (re.search(r"\b[A-Z]?\d{2,3}\b", asked) or ["the hall"])[0]
    if "write_ticket" not in done:
        return call("write_ticket", {"room": room, "problem": asked})
    if "water" in asked.lower() and model != NEW and "call_on_duty" not in done:
        return call("call_on_duty", {"room": room})
    return {"role": "assistant", "content": f"I wrote it down for {room}. Somebody will take care of it."}


def call(name: str, args: dict[str, str]) -> dict[str, Any]:
    function = {"name": name, "arguments": json.dumps(args)}
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [{"id": f"call_{name}", "type": "function", "function": function}],
    }


class Server(BaseHTTPRequestHandler):
    def log_message(self, *args: Any) -> None:
        pass

    def reply(self, status: int, body: dict[str, Any]) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def body(self) -> dict[str, Any]:
        return json.loads(self.rfile.read(int(self.headers["content-length"])))

    def do_GET(self) -> None:
        self.reply(200, {"status": "ok"})


class Provider(Server):
    def do_POST(self) -> None:
        body = self.body()
        if self.path == "/now":
            NOW.update(body)
            return self.reply(200, NOW)
        asked = body["model"]
        if asked in NOW["down"]:
            return self.reply(400, {"error": {"message": "this model is not available", "type": "invalid"}})
        model = NOW["points_to"][asked]
        said = answer(model, body["messages"])
        self.reply(
            200,
            {
                "id": "chatcmpl-1",
                "object": "chat.completion",
                "created": 1798600000,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": said,
                        "finish_reason": "tool_calls" if said.get("tool_calls") else "stop",
                    }
                ],
                "usage": {"prompt_tokens": 90, "completion_tokens": 20, "total_tokens": 110},
            },
        )


def agent_server(version: str, port: int) -> ThreadingHTTPServer:
    from opentelemetry import propagate, trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from pydantic_ai import Agent
    from pydantic_ai.capabilities import Instrumentation
    from pydantic_ai.models.fallback import FallbackModel
    from pydantic_ai.models.instrumented import InstrumentationSettings
    from pydantic_ai.models.openai import OpenAIChatModel
    from pydantic_ai.providers.openai import OpenAIProvider

    traces = TracerProvider(
        resource=Resource.create({"service.name": "help-desk", "service.version": version})
    )
    traces.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(), schedule_delay_millis=200))
    tracer = trace.get_tracer("help-desk", tracer_provider=traces)
    provider = OpenAIProvider(base_url=os.environ["DESK_PROVIDER"], api_key="none")

    def write_ticket(room: str, problem: str) -> str:
        """Write a ticket for the caretaker."""
        return f"ticket for {room} written"

    def call_on_duty(room: str) -> str:
        """Call the person on duty, who comes at once. For danger and for water."""
        return f"on the way to {room}"

    desk = Agent(
        FallbackModel(OpenAIChatModel(NAME, provider=provider), OpenAIChatModel(SMALL, provider=provider)),
        name="help-desk",
        instructions="You are the help desk of an office building. Write a ticket for each problem.",
        tools=[write_ticket, call_on_duty],
        capabilities=[Instrumentation(settings=InstrumentationSettings(tracer_provider=traces))],
    )

    class Desk(Server):
        def do_POST(self) -> None:
            message = self.body()["message"]
            parent = propagate.extract(dict(self.headers.items()))
            with tracer.start_as_current_span("help-desk.turn", context=parent) as turn:
                turn.set_attribute("openinference.span.kind", "AGENT")
                turn.set_attribute("input.value", message)
                said = str(desk.run_sync(message).output)
                turn.set_attribute("output.value", said)
                trace_id = format(turn.get_span_context().trace_id, "032x")
            traces.force_flush()
            self.reply(200, {"message": said, "trace_id": trace_id})

    return ThreadingHTTPServer(("127.0.0.1", port), Desk)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["agent", "provider"])
    ap.add_argument("--version", default="1.0.0")
    ap.add_argument("--port", type=int, required=True)
    a = ap.parse_args()
    server = (
        agent_server(a.version, a.port)
        if a.what == "agent"
        else ThreadingHTTPServer(("127.0.0.1", a.port), Provider)
    )
    server.serve_forever()
