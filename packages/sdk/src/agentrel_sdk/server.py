"""ASGI server exposing an SDK adapter over the AgentReliability wire protocol.

    GET  /agentrel/v1/health
    GET  /agentrel/v1/capabilities
    POST /agentrel/v1/invoke                    {message, session_id, sandbox_id, turn_index, history,
                                                 input, config}
    POST /agentrel/v1/sessions/{id}/reset       {fixture}        (StatefulAgentAdapter only)
    GET  /agentrel/v1/sessions/{id}/state                        (StatefulAgentAdapter only)

Set AGENTREL_SDK_TOKEN to require `Authorization: Bearer <token>` on every request. Pass
`mask=` (see `agentrel_sdk.masking`) to mask personal data in everything the app sends.
"""

import hmac
import inspect
import os
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from agentrel_sdk.adapter import AgentAdapter, capabilities_of
from agentrel_sdk.masking import Marker, TextMask, knowing, mask_span, mask_value
from agentrel_sdk.tracing import recording
from agentrel_sdk.types import AgentRequest, AgentResponse, ExecutionContext

MAX_BODY = 1_000_000


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


def create_app(adapter: AgentAdapter, *, token: str | None = None, mask: TextMask | None = None) -> Starlette:
    secret = token if token is not None else os.environ.get("AGENTREL_SDK_TOKEN")
    caps = capabilities_of(adapter)

    def authorized(request: Request) -> bool:
        if not secret:
            return True
        header = request.headers.get("authorization", "")
        return hmac.compare_digest(header, f"Bearer {secret}")

    async def body_of(request: Request) -> dict[str, Any]:
        raw = await request.body()
        if len(raw) > MAX_BODY:
            raise ValueError("request too large")
        data = (await request.json()) if raw else {}
        if not isinstance(data, dict):
            raise ValueError("JSON object expected")
        return data

    def guard(handler: Any) -> Any:
        async def wrapped(request: Request) -> JSONResponse:
            if not authorized(request):
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            try:
                return await handler(request)
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)

        return wrapped

    async def health(request: Request) -> JSONResponse:
        fn = getattr(adapter, "health", None)
        ok = bool(await _maybe_await(fn())) if fn else True
        return JSONResponse({"ok": ok}, status_code=200 if ok else 503)

    async def capabilities(request: Request) -> JSONResponse:
        return JSONResponse(caps)

    async def invoke(request: Request) -> JSONResponse:
        data = await body_of(request)
        if not isinstance(data.get("message"), str) or not isinstance(data.get("session_id"), str):
            raise ValueError("message and session_id are required strings")
        req = AgentRequest(
            message=data["message"],
            session_id=data["session_id"],
            turn_index=int(data.get("turn_index") or 0),
            history=list(data.get("history") or []),
            input=dict(data.get("input") or {}),
            sandbox_id=str(data.get("sandbox_id") or data["session_id"]),
        )
        with recording(request.headers.get("traceparent")) as rec:
            ctx = ExecutionContext(
                trace_id=rec.trace_id, parent_span_id=rec.parent_id, config=dict(data.get("config") or {})
            )
            resp = await _maybe_await(adapter.invoke(req, ctx))
            if isinstance(resp, str):
                resp = AgentResponse(output=resp)
            if not isinstance(resp, AgentResponse):
                raise ValueError("adapter.invoke must return AgentResponse or str")
            spans = rec.export() if caps["trajectory"] else []
        body: dict[str, Any] = {"output": resp.output, "structured": resp.structured, "spans": spans}
        if mask is not None:
            # nothing unmasked leaves the process; the markers say what was masked, so the
            # platform still sees a leak it never receives
            found: list[Marker] = []
            one = knowing(mask, data, resp.output, resp.structured, spans)
            body["output"] = mask_value(resp.output, one, "output", found)
            body["structured"] = mask_value(resp.structured, one, "structured", found)
            body["spans"] = [mask_span(sp, one) for sp in spans]
            body["redactions"] = found
        return JSONResponse(body)

    async def reset(request: Request) -> JSONResponse:
        if not caps["state"]:
            return JSONResponse({"error": "adapter is not stateful"}, status_code=404)
        data = await body_of(request)
        await _maybe_await(adapter.reset(request.path_params["session_id"], dict(data.get("fixture") or {})))  # type: ignore[attr-defined]
        return JSONResponse({"ok": True})

    async def state(request: Request) -> JSONResponse:
        if not caps["state"]:
            return JSONResponse({"error": "adapter is not stateful"}, status_code=404)
        snap = await _maybe_await(adapter.snapshot_state(request.path_params["session_id"]))  # type: ignore[attr-defined]
        return JSONResponse(snap if mask is None else mask_value(snap, knowing(mask, snap), "", []))

    return Starlette(
        routes=[
            Route("/agentrel/v1/health", guard(health)),
            Route("/agentrel/v1/capabilities", guard(capabilities)),
            Route("/agentrel/v1/invoke", guard(invoke), methods=["POST"]),
            Route("/agentrel/v1/sessions/{session_id}/reset", guard(reset), methods=["POST"]),
            Route("/agentrel/v1/sessions/{session_id}/state", guard(state)),
        ]
    )


def serve(adapter: AgentAdapter, host: str = "127.0.0.1", port: int = 8200) -> None:  # pragma: no cover
    import uvicorn

    uvicorn.run(create_app(adapter), host=host, port=port)
