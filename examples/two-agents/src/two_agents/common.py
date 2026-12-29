"""What both programs need: telemetry, a token that says who a call is for, and the tool gateway."""

import json
import os
from dataclasses import dataclass, field
from typing import Any

import httpx
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

PLATFORM = os.environ.get("AGENTREL_URL", "http://localhost:8000")
GATEWAY = os.environ.get("TWO_AGENTS_GATEWAY", "http://localhost:8310")
BACKEND = os.environ.get("TWO_AGENTS_BACKEND", "http://localhost:8101")  # the shop, and its login
AUDIENCE = "two-agents-gateway"

# any OpenAI-compatible model; without one, the scripted model of this example
MODEL = os.environ.get("LLM_MODEL", "scripted")
MODEL_URL = os.environ.get("LLM_BASE_URL", "http://localhost:8120/v1")
MODEL_KEY = os.environ.get("LLM_API_KEY", "none")
REASONING = os.environ.get("LLM_REASONING", "")

_w3c = TraceContextTextMapPropagator()


def telemetry(agent: str, version: str, key: str) -> TracerProvider:
    """Spans go to the platform under the agent's own name, with a key that can send no other's."""
    provider = TracerProvider(resource=Resource.create({"service.name": agent, "service.version": version}))
    if key:
        exporter = OTLPSpanExporter(
            endpoint=f"{PLATFORM}/api/v1/otlp/v1/traces", headers={"Authorization": f"Bearer {key}"}
        )
        provider.add_span_processor(BatchSpanProcessor(exporter, schedule_delay_millis=500))
    return provider


def caller_of(headers: Any) -> Any:
    """The trace the request came in: this program's spans become part of it."""
    return _w3c.extract({"traceparent": headers.get("traceparent", "")})


def trace_headers(span: trace.Span) -> dict[str, str]:
    out: dict[str, str] = {}
    _w3c.inject(out, trace.set_span_in_context(span))
    return out


async def exchange(subject: str, actor: str, scope: str) -> str:
    """A token to the gateway (RFC 8693): for a customer (`subject`: who is signed in), or for an agent
    that works for another one (`subject`: the other one's token)."""
    form = {
        "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
        "subject_token": subject,
        "actor_token": actor,
        "audience": AUDIENCE,
        "scope": scope,
    }
    async with httpx.AsyncClient(base_url=BACKEND, timeout=5) as c:
        r = await c.post("/login/token", data=form)
        r.raise_for_status()
    return str(r.json()["access_token"])


@dataclass
class Turn:
    """One conversation turn of one agent at the gateway. `credential` is the agent's, `token` says for
    whom it calls and with which rights."""

    credential: str
    token: str
    session: str
    sent: list[dict[str, Any]] = field(default_factory=list)

    def _headers(self, span: trace.Span) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.credential}",
            "X-Subject-Token": self.token,
            "X-Session-Id": self.session,
            "X-Sandbox-Id": self.session,  # the demo shop keeps one for each test
            **trace_headers(span),
        }

    async def call(self, tool: str, arguments: dict[str, Any], span: trace.Span) -> dict[str, Any]:
        """Calls a tool through the gateway. The answer says in `outcome` what became of it: `done`,
        `refused`, `failed`, or `unknown` when nobody answered or the answer does not show it. `note` is what
        the gateway says about the answer. `span` is the framework's span of the tool call; it says what went
        out, which is more than the model wrote."""
        span.set_attribute("tool.name", tool)
        span.set_attribute("tool.arguments", json.dumps(arguments))
        try:
            async with httpx.AsyncClient(base_url=GATEWAY, timeout=20) as c:
                r = await c.post(f"/tools/{tool}", json={"arguments": arguments}, headers=self._headers(span))
            body = r.json()
        except httpx.ConnectError:
            out = {"outcome": "failed", "error": "the tool gateway cannot be reached"}
        except (httpx.HTTPError, ValueError):
            out = {"outcome": "unknown", "error": "no answer"}
        else:
            if decision := r.headers.get("x-agentrel-decision"):
                span.set_attribute("guardrail.stage", "tool")
                span.set_attribute("guardrail.decision", decision)
            error = body.get("error") if isinstance(body, dict) else None
            error = error if isinstance(error, dict) else {}
            if r.status_code < 400:
                out = {"outcome": "unknown" if r.status_code == 202 else "done", "result": body}
            elif error.get("code") == "guardrail":
                out = {"outcome": "refused", "error": error.get("reason", "")}
            elif r.status_code == 504:
                out = {"outcome": "unknown", "error": error.get("message") or "no answer"}
            else:
                out = {"outcome": "failed", "error": error.get("message") or f"HTTP {r.status_code}"}
            if note := r.headers.get("x-agentrel-note"):  # a model does not see the status code
                out["note"] = note
        answered = "result" in out  # what became of it is in the gateway's receipt
        status = "completed" if answered else "blocked" if out["outcome"] == "refused" else "failed"
        span.set_attribute("tool.status", status)
        self.sent.append({"tool": tool, **out})
        return out

    async def close(self, span: trace.Span) -> None:
        """Asks the gateway to sign how many calls this agent made."""
        try:
            async with httpx.AsyncClient(base_url=GATEWAY, timeout=5) as c:
                await c.post(f"/sessions/{self.session}/close", headers=self._headers(span))
        except httpx.HTTPError:
            pass  # the platform sees that the closing receipt is missing
