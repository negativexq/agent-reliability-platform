"""MCP servers behind the gateway (ADR-0021 stage 5), reached over streamable HTTP.

The gateway is the client of each server in its own name. With `auth` it takes tokens with the
client credentials grant (MCP extension `io.modelcontextprotocol/oauth-client-credentials`):
the server's 401 names its protected resource metadata (RFC 9728), that names the
authorization server, whose metadata (RFC 8414) must carry the configured issuer; the token is
requested for the server's URL (RFC 8707) and kept until it expires or the server refuses it.
The agent's own credential never leaves the gateway.

Both protocol eras are spoken: the first call finds out which one the server takes
(`server/discover`, else the `initialize` handshake); later calls to a 2026-07-28 server go out
as single requests without probing again. A call opens its own connection, so a legacy server
sees one short session per call.
"""

import contextlib
import logging
import time
from collections.abc import AsyncIterator, Callable, Mapping
from pathlib import Path
from typing import Any, cast

import anyio
import httpx2
import mcp_types as types
from mcp.client.auth import OAuthClientProvider, OAuthFlowError, TokenStorage
from mcp.client.auth.extensions.client_credentials import (
    ClientCredentialsOAuthProvider,
    PrivateKeyJWTOAuthProvider,
    SignedJWTParameters,
)
from mcp.client.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from mcp.shared.exceptions import MCPError
from mcp_types import HEADER_MISMATCH, RequestParamsMeta
from mcp_types.version import MODERN_PROTOCOL_VERSIONS
from pydantic import ValidationError

from agentrel_gateway.config import McpServer, resolve
from agentrel_gateway.pins import GONE, Definition, definition, differs

log = logging.getLogger("agentrel_gateway")
CLIENT_INFO = types.Implementation(name="agentrel-gateway", version="0.1.0")
TOOLS_TTL_S = 60


class UpstreamError(Exception):
    """A call that got no result: `kind` is timeout, unreachable, auth or protocol."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind, self.message = kind, message


class MemoryTokens(TokenStorage):
    """Tokens in this process only: a restarted gateway asks for a new one."""

    def __init__(self) -> None:
        self.tokens: OAuthToken | None = None
        self.client_info: OAuthClientInformationFull | None = None

    async def get_tokens(self) -> OAuthToken | None:
        return self.tokens

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self.tokens = tokens

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        return self.client_info

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self.client_info = client_info


def _leaf(exc: BaseException) -> BaseException:
    """The first real error inside the task groups' exception groups."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


def _classify(exc: BaseException) -> UpstreamError:
    exc = _leaf(exc)
    if isinstance(exc, UpstreamError):
        return exc
    if isinstance(exc, MCPError):
        return UpstreamError("protocol", f"MCP error {exc.code}: {exc}"[:300])
    if isinstance(exc, OAuthFlowError):
        return UpstreamError("auth", f"authorization failed: {exc}"[:300])
    if isinstance(exc, httpx2.HTTPStatusError) and exc.response.status_code in (401, 403):
        return UpstreamError(
            "auth", f"the server refused the gateway's token (HTTP {exc.response.status_code})"
        )
    if isinstance(exc, httpx2.ConnectTimeout | httpx2.PoolTimeout):  # never connected: not sent
        return UpstreamError("unreachable", "the MCP server did not accept the connection in time")
    if isinstance(exc, httpx2.TimeoutException | TimeoutError):
        return UpstreamError("timeout", "the MCP server did not answer in time")
    if isinstance(exc, httpx2.HTTPError | OSError):
        return UpstreamError("unreachable", f"the MCP server is unreachable: {type(exc).__name__}")
    if isinstance(exc, ValidationError):
        return UpstreamError("protocol", "the MCP server's answer does not follow the protocol")
    log.warning("MCP call failed: %r", exc)
    return UpstreamError("protocol", f"the MCP call failed: {type(exc).__name__}")


class McpUpstream:
    def __init__(
        self,
        name: str,
        server: McpServer,
        path: Callable[[str], Path],
        transport: httpx2.AsyncBaseTransport | None = None,
        pins: dict[str, Definition] | None = None,
    ) -> None:
        self.pins = pins
        self.changed: dict[str, list[str]] = {}  # tool -> the parts that are not as pinned
        self.name, self.server, self.transport = name, server, transport
        self.headers = {h: resolve(v) for h, v in server.headers.items()}
        self.auth = self._provider(path)
        self.mode = "auto"  # then the version the server took, or "legacy"
        self.discovered: types.DiscoverResult | None = None
        self._tools: list[types.Tool] | None = None
        self._tools_at = 0.0
        self.by_upstream = {server.upstream_name(t): t for t in server.tools}

    def _provider(self, path: Callable[[str], Path]) -> OAuthClientProvider | None:
        a = self.server.auth
        if a is None:
            return None
        if a.client_secret is not None:
            return ClientCredentialsOAuthProvider(
                server_url=self.server.url,
                storage=MemoryTokens(),
                client_id=a.client_id,
                client_secret=resolve(a.client_secret),
                token_endpoint_auth_method=a.method,
                scope=a.scope,
                issuer=a.issuer,
            )
        assert a.private_key_file is not None
        jwt = SignedJWTParameters(
            issuer=a.client_id,
            subject=a.client_id,
            signing_key=path(a.private_key_file).read_text(),
            signing_algorithm=a.algorithm,
        )
        return PrivateKeyJWTOAuthProvider(
            server_url=self.server.url,
            storage=MemoryTokens(),
            client_id=a.client_id,
            assertion_provider=jwt.create_assertion_provider(),
            scope=a.scope,
            issuer=a.issuer,
        )

    def forwarded(self, headers: Mapping[str, str]) -> dict[str, str]:
        return {h: v for h in self.server.forward_headers if (v := headers.get(h.lower())) is not None}

    @contextlib.asynccontextmanager
    async def _connect(self, headers: Mapping[str, str]) -> AsyncIterator[Client]:
        http = httpx2.AsyncClient(
            auth=self.auth,
            headers={**self.headers, **self.forwarded(headers)},
            timeout=httpx2.Timeout(self.server.timeout_s),
            transport=self.transport,
        )
        pinned = self.mode not in ("auto", "legacy")
        async with (
            http,
            Client(
                streamable_http_client(self.server.url, http_client=http),
                mode=self.mode,
                prior_discover=self.discovered if pinned else None,
                read_timeout_seconds=self.server.timeout_s,
                client_info=CLIENT_INFO,
                cache=None,
            ) as client,
        ):
            if self.mode == "auto":
                if client.protocol_version in MODERN_PROTOCOL_VERSIONS:
                    self.discovered = await client.session.discover()
                    self.mode = client.protocol_version
                else:
                    self.mode = "legacy"
            yield client

    async def _run(self, headers: Mapping[str, str], job: Callable[[Client], Any]) -> Any:
        try:
            with anyio.fail_after(self.server.timeout_s):
                async with self._connect(headers) as client:
                    return await job(client)
        except BaseException as exc:  # noqa: BLE001 - every failure becomes a classified error
            if isinstance(exc, anyio.get_cancelled_exc_class()):
                raise
            err = _classify(exc)
            if err.kind == "protocol":  # the server may have changed: find out again next time
                self.mode, self.discovered = "auto", None
            raise err from None

    def offered(self, listed: list[types.Tool]) -> list[types.Tool]:
        """What the agent gets to see: with pins, their text, of the tools that are still as pinned."""
        if self.pins is None:
            return listed
        return [
            types.Tool.model_validate({**self.pins[name], "name": name})
            for name in dict.fromkeys(t.name for t in listed)
            if name not in self.changed
        ]

    async def tools(self, headers: Mapping[str, str]) -> list[types.Tool]:
        """The configured tools as the server describes them, under the names the agent uses. Listed at
        most `TOOLS_TTL_S` ago; with pins, `changed` is as old as that."""
        if self._tools is not None and time.monotonic() - self._tools_at < TOOLS_TTL_S:
            return self._tools

        async def listing(client: Client) -> list[types.Tool]:
            found: list[types.Tool] = []
            cursor: str | None = None
            for _ in range(50):
                page = await client.list_tools(cursor=cursor)
                found.extend(page.tools)
                cursor = page.next_cursor
                if not cursor:
                    break
            return found

        offered = [
            t.model_copy(update={"name": self.by_upstream[t.name]})
            for t in await self._run(headers, listing)
            if t.name in self.by_upstream
        ]
        if self.pins is not None:
            found: dict[str, set[str]] = {}
            for t in offered:  # one listed twice is as pinned when each of them is
                d = definition(t) | {"name": self.server.upstream_name(t.name)}
                found.setdefault(t.name, set()).update(differs(self.pins[t.name], d))
            self.changed = {
                tool: sorted(parts) for tool in self.server.tools if (parts := found.get(tool, {GONE}))
            }
        self._tools, self._tools_at = offered, time.monotonic()
        return offered

    async def call(
        self, tool: str, arguments: dict[str, Any], meta: dict[str, Any], headers: Mapping[str, str]
    ) -> types.CallToolResult:
        name = self.server.upstream_name(tool)

        async def one_request(client: Client) -> types.CallToolResult:
            # The result goes to the agent as it came: the gateway neither validates it against
            # the tool's output schema nor lists the tools to do so (the agent's client does).
            request = types.CallToolRequest(
                params=types.CallToolRequestParams(
                    name=name, arguments=arguments, _meta=cast(RequestParamsMeta, meta) if meta else None
                )
            )
            try:
                return await client.session.send_request(request, types.CallToolResult)
            except MCPError as exc:
                if exc.code != HEADER_MISMATCH:
                    raise
                # the tool mirrors arguments into headers: the full path lists it and sends them
                return await client.call_tool(
                    name, arguments, meta=cast(RequestParamsMeta, meta) if meta else None
                )

        return await self._run(headers, one_request)  # type: ignore[no-any-return]
