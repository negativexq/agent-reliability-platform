"""The MCP endpoints, served by the API itself over streamable HTTP.

- `/api/v1/mcp`: the read tools (traces, findings, monitors, release gates, comparisons).
- `/api/v1/mcp/write`: the read tools plus the write tools (save a scenario, start a run,
  acknowledge or resolve a finding). The API still checks the key's role on every call.

Both take the same API keys as the REST API (`Authorization: Bearer <key>`); a request
without a working key is refused before it reaches the MCP layer, and telemetry keys are
refused like they are on every route but trace ingest. Each key may send
`mcp_requests_per_minute` requests a minute (429 with Retry-After past that).

The transport is stateless with JSON responses: every request stands alone, so the endpoints
scale with the API's replicas and need no session store.
"""

import hashlib
import math
import time
from collections import deque
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from mcp.server.mcpserver import MCPServer
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from agentrel_api.core.config import get_settings
from agentrel_api.modules.mcp import platform, tools

READ_PATH = "/api/v1/mcp"
WRITE_PATH = "/api/v1/mcp/write"

# The SDK's DNS-rebinding protection checks Host and Origin against a fixed list, which is for
# servers that trust whoever can reach them. These endpoints require an API key in a header on
# every request, which a page in a browser cannot send for another origin (CORS), so the list
# would only break deployments behind other host names.
_TRANSPORT = TransportSecuritySettings(enable_dns_rebinding_protection=False)


def _refuse(status: int, code: str, message: str, headers: dict[str, str] | None = None) -> JSONResponse:
    if status == 401:
        headers = {"WWW-Authenticate": 'Bearer realm="agentreliability"'}
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status, headers=headers)


class RateLimit:
    """Requests per API key in a sliding minute, kept in this process. A coding agent can
    loop on tool calls; this keeps one key from flooding the API. With several replicas each
    keeps its own count, so the effective limit is per replica."""

    def __init__(self) -> None:
        self.hits: dict[str, deque[float]] = {}

    @staticmethod
    def _id(key: str) -> str:
        return hashlib.sha256(key.encode()).hexdigest()

    def forget(self, key: str) -> None:
        """A key that turned out not to exist: made-up keys must not fill the memory."""
        self.hits.pop(self._id(key), None)

    def wait(self, key: str, per_minute: int) -> int:
        """0 when the request may go ahead (and counts it), else seconds until it may."""
        if per_minute <= 0:
            return 0
        now = time.monotonic()
        q = self.hits.setdefault(self._id(key), deque())
        while q and q[0] <= now - 60:
            q.popleft()
        if len(q) >= per_minute:
            return max(1, math.ceil(q[0] + 60 - now))
        q.append(now)
        if len(self.hits) > 10_000:  # drop keys that went quiet
            for k in [k for k, v in self.hits.items() if not v or v[-1] <= now - 60]:
                del self.hits[k]
        return 0


limits = RateLimit()


class Endpoint:
    """One MCP endpoint: checks the caller's key against the API, then hands the request to
    the session manager of the current lifespan."""

    def __init__(self, server: MCPServer, *, write: bool):
        self.server, self.write = server, write
        self.manager: StreamableHTTPSessionManager | None = None

    def new_manager(self) -> StreamableHTTPSessionManager:
        # A manager runs once; each lifespan of the app (and each test client) gets its own.
        self.manager = StreamableHTTPSessionManager(
            app=self.server._lowlevel_server,
            json_response=True,
            stateless=True,
            security_settings=_TRANSPORT,
        )
        return self.manager

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        if self.manager is None:
            await _refuse(503, "unavailable", "the MCP endpoint is starting")(scope, receive, send)
            return
        auth = Headers(scope=scope).get("authorization", "")
        # the key itself is counted: "bearer  <key>" is the same caller as "Bearer <key>"
        key = auth[7:].strip()
        if not auth.lower().startswith("bearer ") or not key:
            await _refuse(401, "unauthenticated", "send an API key: Authorization: Bearer <key>")(
                scope, receive, send
            )
            return
        retry = limits.wait(key, get_settings().mcp_requests_per_minute)
        if retry:
            await _refuse(
                429,
                "rate_limited",
                f"too many MCP requests for this API key: try again in {retry}s",
                {"Retry-After": str(retry)},
            )(scope, receive, send)
            return
        # The key is checked on every request (not cached), so a revoked key stops at once.
        async with platform.client() as c:
            me = await c.get("/api/v1/me", headers={"Authorization": auth})
        if me.status_code == 401:
            limits.forget(key)
        if me.status_code != 200:
            try:
                message = me.json()["error"]["message"]
            except (ValueError, KeyError, TypeError):
                message = "the API key was rejected"
            code = "unauthenticated" if me.status_code == 401 else "forbidden"
            await _refuse(me.status_code, code, message)(scope, receive, send)
            return
        if self.write and me.json().get("use") in ("mcp:read", "read"):
            message = f"this key reads only: use {READ_PATH}, or a key for the write tools"
            await _refuse(403, "forbidden", message)(scope, receive, send)
            return
        await self.manager.handle_request(scope, receive, send)


read_endpoint = Endpoint(tools.build("agentreliability", write=False), write=False)
write_endpoint = Endpoint(tools.build("agentreliability-write", write=True), write=True)


def mount(app: Starlette) -> None:
    """Register both endpoints on the app; tools call back into `app`."""
    platform.bind(app)
    for path, endpoint in ((READ_PATH, read_endpoint), (WRITE_PATH, write_endpoint)):
        app.router.routes.append(
            Route(path, endpoint, methods=["GET", "POST", "DELETE"], include_in_schema=False)
        )


@asynccontextmanager
async def running() -> AsyncIterator[None]:
    """Run both endpoints' session managers for the lifetime of the app."""
    async with AsyncExitStack() as stack:
        for endpoint in (read_endpoint, write_endpoint):
            await stack.enter_async_context(endpoint.new_manager().run())
        try:
            yield
        finally:
            read_endpoint.manager = write_endpoint.manager = None
