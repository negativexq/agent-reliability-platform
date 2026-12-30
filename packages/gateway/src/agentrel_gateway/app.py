"""HTTP face of the gateway.

    POST /tools/{tool}             {"arguments": {...}}  → the upstream's answer, or a refusal
    POST /mcp                      the same calls over MCP (streamable HTTP; mcp_server.py)
    POST /sessions/{id}/close      signs a close receipt with the calls seen in the session
    GET, POST /boundary            what a probe has to try, and what it reached (boundary.py)
    GET  /health                   what the gateway holds, and whether it takes calls (503 if not)
    GET  /ready, /live             whether to send it calls, and whether a restart would help
    GET  /metrics                  for Prometheus, with `metrics.token` (metrics.py)

The agent sends `Authorization: Bearer <its credential>`, `X-Session-Id`, and, when it has
them, `traceparent`, `X-Tool-Call-Id` (gen_ai.tool.call.id), `X-Execution-Id` and
`X-End-User`. Every answer carries `X-Agentrel-Receipt` and `X-Agentrel-Decision`; the answer
of an MCP tool is its MCP result (`X-Agentrel-Protocol: mcp`).
"""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field
from starlette.routing import Route

from agentrel_gateway.mcp_client import TOOLS_TTL_S
from agentrel_gateway.mcp_server import Endpoint
from agentrel_gateway.metrics import CONTENT_TYPE
from agentrel_gateway.service import ToolGateway
from agentrel_gateway.stopped import ASK_S

log = logging.getLogger("agentrel_gateway")
SIGNER_RETRY_S = 5
DISK_RETRY_S = 1


class CallBody(BaseModel):
    arguments: dict[str, Any] = Field(default_factory=dict)


class ProbeBody(BaseModel):
    check: str
    reached: dict[str, bool]


async def _every(seconds: float, job: Any) -> None:
    while True:
        await asyncio.sleep(seconds)
        try:
            await job()
        except Exception:  # noqa: BLE001 - a failed round is retried on the next one
            log.exception("background job failed")


def create_app(gw: ToolGateway, *, background: bool = True) -> FastAPI:
    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        tasks: list[asyncio.Task[Any]] = []
        if background:
            await gw.ask_stop()  # the agent may have been stopped while the gateway was away
            await gw.checkpoint()  # the chain's tip as the gateway starts
            tasks.append(asyncio.create_task(_every(gw.config.checkpoint_s, gw.checkpoint)))
            # calls of unknown outcome: looked up now (a restart is when they appear), then
            # again each round until the system of record decides them
            if gw.unresolved.count():
                tasks.append(asyncio.create_task(gw.reconcile()))
            tasks.append(asyncio.create_task(_every(gw.config.reconcile_s, gw.reconcile)))
            tasks.append(asyncio.create_task(_every(gw.config.reconcile_s, gw.look_again)))
            tasks.append(asyncio.create_task(_every(gw.config.checkpoint_s, gw.store.sweep)))
            tasks.append(asyncio.create_task(_every(gw.config.checkpoint_s, gw.changes.sweep)))
            tasks.append(asyncio.create_task(_every(DISK_RETRY_S, gw.write_again)))
            if gw.config.signing.vault is not None:
                tasks.append(asyncio.create_task(_every(SIGNER_RETRY_S, gw.ask_signer_again)))
            if gw.config.tool_definitions is not None:
                tasks.append(asyncio.create_task(gw.watch_tools()))
                tasks.append(asyncio.create_task(_every(TOOLS_TTL_S / 2, gw.watch_tools)))
            if gw.config.platform is not None:
                tasks.append(asyncio.create_task(_every(gw.config.platform.interval_s, gw.ship)))
                tasks.append(asyncio.create_task(_every(ASK_S, gw.watch_stop)))
        try:
            yield
        finally:
            for t in tasks:
                t.cancel()
        if background and gw.config.platform is not None:
            with contextlib.suppress(Exception):
                await gw.ship()
        if gw.shared_db is not None:
            await gw.shared_db.close()

    class ForAgents(APIRoute):
        """The credential is checked before the body is read: who has none makes the gateway read nothing."""

        refuse = staticmethod(gw.unknown_agent)

        def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
            handle = super().get_route_handler()

            async def checked(request: Request) -> Response:
                if (refused := self.refuse(request.headers)) is not None:
                    return Response(refused.body, status_code=refused.status, headers=refused.headers)
                return await handle(request)

            return checked

    class ForProbes(ForAgents):
        refuse = staticmethod(gw.unknown_probe)

    app = FastAPI(
        title=f"agentrel-gateway {gw.config.gateway_id}",
        lifespan=lifespan,
        max_body_size=gw.config.max_request_bytes,
    )
    agents = APIRouter(route_class=ForAgents)

    @agents.post("/tools/{tool}")
    async def call(tool: str, body: CallBody, request: Request) -> Response:
        a = await gw.call(tool, body.arguments, request.headers)
        return Response(a.body, status_code=a.status, headers=a.headers)

    @agents.post("/sessions/{session_id}/close")
    async def close(session_id: str, request: Request) -> Response:
        a = await gw.close(session_id, request.headers)
        return Response(a.body, status_code=a.status, headers=a.headers)

    probes = APIRouter(route_class=ForProbes)

    @probes.get("/boundary")
    async def begin_probe() -> Response:
        a = await gw.begin_probe()
        return Response(a.body, status_code=a.status, headers=a.headers)

    @probes.post("/boundary")
    async def end_probe(body: ProbeBody) -> Response:
        a = await gw.end_probe(body.check, body.reached)
        return Response(a.body, status_code=a.status, headers=a.headers)

    app.include_router(agents)
    app.include_router(probes)
    app.router.routes.append(Route("/mcp", Endpoint(gw), methods=["GET", "POST", "DELETE"]))

    @app.get("/health")
    async def health() -> JSONResponse:
        state = await gw.state()
        return JSONResponse({**gw.health(), "status": state}, status_code=200 if state == "ok" else 503)

    @app.get("/ready")
    async def ready() -> JSONResponse:
        state = await gw.state()
        return JSONResponse({"status": state}, status_code=200 if state == "ok" else 503)

    @app.get("/live")
    async def live() -> JSONResponse:
        # nothing that passes by itself, or that a restart would not change: a restart forgets facts and
        # tokens, and a call under way is signed as of unknown outcome
        if gw.needs_restart:
            return JSONResponse({"status": "needs_restart"}, status_code=503)
        return JSONResponse({"status": "ok"})

    @app.get("/metrics")
    async def metrics(request: Request) -> Response:
        if (refused := gw.unknown_reader(request.headers)) is not None:
            return Response(refused.body, status_code=refused.status, headers=refused.headers)
        return Response(gw.metrics.text(gw, await gw.state()), media_type=CONTENT_TYPE)

    return app
