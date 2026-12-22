"""Calls to the platform's own REST API, made in process with the MCP caller's credentials.

Every MCP tool goes through the same routes the console and the CLI use, with the caller's
`Authorization` header: roles, workspace scoping, telemetry-key refusal and validation all
stay where they are, and the MCP server holds no data access of its own.
"""

import re
from typing import Any
from urllib.parse import unquote

import httpx
from mcp.server.mcpserver.exceptions import ToolError
from starlette.types import ASGIApp, Receive, Scope, Send

from agentrel_api.core.auth import VIA_MCP
from agentrel_api.core.text import visible

_app: ASGIApp | None = None


def bind(app: ASGIApp) -> None:
    """The ASGI app the calls go to (the FastAPI app this server is mounted in)."""
    global _app
    _app = app


async def _marked(scope: Scope, receive: Receive, send: Send) -> None:
    """The app, told that the request is an MCP tool's: only then is an MCP key accepted."""
    assert _app is not None
    await _app({**scope, VIA_MCP: True}, receive, send)


def client() -> httpx.AsyncClient:
    if _app is None:
        raise RuntimeError("the MCP server is not bound to the API app")
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_marked), base_url="http://agentrel.internal", timeout=60
    )


def _message(r: httpx.Response) -> str:
    try:
        err = r.json().get("error") or {}
        return visible(str(err.get("message") or r.reason_phrase))
    except ValueError:
        return r.reason_phrase or f"HTTP {r.status_code}"


# A tool puts an id it was given into a path. The id must not lead out of it: with "../" or
# "?" in it, a tool that acknowledges a finding would call another route with the caller's key.
# "%" only where the tool quoted the id itself (a session id is any text).
_PATH = re.compile(r"(/[A-Za-z0-9._~@:+-]+)+|/sessions/[A-Za-z0-9._~%-]+")


def _checked(path: str) -> str:
    if not _PATH.fullmatch(path) or any(unquote(s) in (".", "..") for s in path.split("/")):
        raise ToolError("not found: that is not an id")
    return path


class Platform:
    """The REST API as the MCP caller: `get`/`post` return parsed JSON or raise a ToolError
    whose message says what went wrong in the API's own words."""

    def __init__(self, authorization: str, correlation_id: str | None = None):
        self.headers = {"Authorization": authorization}
        if correlation_id:
            self.headers["X-Correlation-Id"] = correlation_id

    async def request(self, method: str, path: str, **kw: Any) -> Any:
        params = {k: v for k, v in (kw.pop("params", None) or {}).items() if v is not None}
        async with client() as c:
            r = await c.request(method, "/api/v1" + _checked(path), params=params, headers=self.headers, **kw)
        if r.status_code == 401:
            raise ToolError("the API key was rejected: check the key the MCP client sends")
        if r.status_code == 403:
            raise ToolError(f"not allowed: {_message(r)}")
        if r.status_code == 404:
            raise ToolError(f"not found: {path}")
        if r.status_code >= 400:
            raise ToolError(_message(r))
        return r.json() if r.content else None

    async def get(self, path: str, **params: Any) -> Any:
        return await self.request("GET", path, params=params)

    async def post(self, path: str, body: Any = None) -> Any:
        return await self.request("POST", path, json=body if body is not None else {})

    async def put(self, path: str, body: Any) -> Any:
        return await self.request("PUT", path, json=body)

    async def try_get(self, path: str, **params: Any) -> Any | None:
        """The resource, or None when it does not exist (any other error still raises)."""
        try:
            return await self.get(path, **params)
        except ToolError as exc:
            if str(exc).startswith("not found"):
                return None
            raise
