"""MCP face of the gateway (ADR-0021 stage 5): `POST /mcp`, streamable HTTP, both protocol
eras (2026-07-28 single requests and the older `initialize` sessions), JSON answers.

`tools/list` offers the configured tools of the MCP servers behind the gateway, as those
servers describe them or as they were pinned (pins.py). `tools/call` goes through the same
path as `POST /tools/{tool}`: the guardrail decides, the gateway calls the server in its own
name, and a receipt is signed whatever the outcome. A refusal or a failed call is a result
with `isError`; every result carries `_meta["agentrel/receipt"]` and `_meta["agentrel/decision"]`.

The agent authenticates with its gateway credential (`Authorization: Bearer`) on every
request and names its session with `X-Session-Id` or `_meta["agentrel/session_id"]`. Trace
context comes from `_meta.traceparent` (SEP-414), else the `traceparent` header; the tool call
id, execution and end user from `_meta["agentrel/tool_call_id"]` (`/execution_id`,
`/end_user`) or the same headers as over HTTP.
"""

import json
import logging
from typing import Any

import mcp_types as types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.exceptions import MCPError
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from agentrel_gateway.mcp_client import UpstreamError
from agentrel_gateway.service import (
    META_DECISION,
    META_RECEIPT,
    STOPPED,
    Outcome,
    ToolGateway,
    result_json,
)

log = logging.getLogger("agentrel_gateway")
RESERVED_META = "io.modelcontextprotocol/"
# MCP has no status codes, and the body alone reads like a success: asked with it, a model told the customer
# "I've refunded" in 10 of 10 conversations (ADR-0051)
ONLY_ACCEPTED = (
    "The tool accepted this call (HTTP 202). It has not said that the work is done, and it can still fail."
)
# an empty answer reads like a success too: 10 of 10 (docs/research/claims-model.md, ADR-0054)
NOT_SHOWN = "The tool answered this call, but its answer does not show that the work is done."


def _text(message: str) -> list[types.ContentBlock]:
    return [types.TextContent(type="text", text=message)]


def to_result(out: Outcome) -> types.CallToolResult:
    """An outcome in MCP terms: what the server answered, or an error result saying why not."""
    meta = {META_RECEIPT: out.receipt_id, META_DECISION: out.decision} if out.receipt_id else None
    if out.result is not None:
        # the server's protocol stamps (its serverInfo, ...) are about the hop behind the gateway:
        # the agent gets the gateway's own
        kept = {k: v for k, v in (out.result.meta or {}).items() if not k.startswith(RESERVED_META)}
        content = [*out.result.content, *(_text(NOT_SHOWN) if out.open else [])]
        return out.result.model_copy(update={"content": content, "meta": {**kept, **(meta or {})} or None})
    if out.refusal is not None:
        r = out.refusal
        why = f"{r['outcome']} by the tool gateway" + (f" ({r['rule']})" if r.get("rule") else "")
        return types.CallToolResult(
            content=_text(f"{why}: {r.get('reason', '')}"),
            structured_content={"error": r},
            is_error=True,
            _meta=meta,
        )
    if out.error is not None:
        status, code, message = out.error
        return types.CallToolResult(
            content=_text(f"{code}: {message}"),
            structured_content={"error": {"code": code, "message": message, "status": status}},
            is_error=True,
            _meta=meta,
        )
    assert out.answer is not None  # an HTTP route called over MCP: its body as text
    a = out.answer
    body = a.body.decode(errors="replace")
    structured = None
    try:
        parsed = json.loads(body)
        structured = parsed if isinstance(parsed, dict) else None
    except ValueError:
        pass
    said = _text(body) + (_text(NOT_SHOWN if out.open else ONLY_ACCEPTED) if a.status == 202 else [])
    return types.CallToolResult(
        content=said, structured_content=structured, is_error=a.status >= 400, _meta=meta
    )


def build(gw: ToolGateway) -> Server[Any]:
    async def list_tools(ctx: Any, _params: Any) -> types.ListToolsResult:
        headers = ctx.request.headers if ctx.request is not None else {}
        offered: list[types.Tool] = []
        for upstream in gw.mcp.values():
            try:
                listed = await upstream.tools(headers)
                # log_only holds nothing back: the agent sees what it would see without the gateway
                offered.extend(upstream.offered(listed) if gw.config.mode == "enforce" else listed)
            except UpstreamError as exc:
                # one server down leaves the others' tools on offer
                log.warning("MCP server %s: tools not listed: %s", upstream.name, exc.message)
        return types.ListToolsResult(tools=offered)

    async def call_tool(ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
        headers = dict(ctx.request.headers) if ctx.request is not None else {}
        out = await gw.invoke(params.name, dict(params.arguments or {}), headers, dict(params.meta or {}))
        if out.error is not None and out.error[1] == "gateway_stopped":
            raise MCPError(types.INTERNAL_ERROR, STOPPED)
        return to_result(out)

    return Server("agentrel-gateway", version="0.1.0", on_list_tools=list_tools, on_call_tool=call_tool)


class Endpoint:
    """Checks the agent's credential, then serves the request. The transport is stateless,
    so each request gets its own session manager: nothing to run at startup, nothing shared."""

    def __init__(self, gw: ToolGateway) -> None:
        self.gw, self.server = gw, build(gw)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = Headers(scope=scope)
        if self.gw._credential({"authorization": headers.get("authorization", "")}) is None:
            await JSONResponse(
                {"error": {"code": "unauthenticated", "message": "unknown agent credential"}},
                status_code=401,
                headers={"WWW-Authenticate": 'Bearer realm="agentrel-gateway"'},
            )(scope, receive, send)
            return
        if self.gw.broken:
            await JSONResponse({"error": {"code": "gateway_stopped", "message": STOPPED}}, status_code=503)(
                scope, receive, send
            )
            return
        manager = StreamableHTTPSessionManager(
            app=self.server,
            json_response=True,
            stateless=True,
            # the credential is a header on every request, which a page cannot send cross-origin
            security_settings=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )
        async with manager.run():
            await manager.handle_request(scope, receive, send)


__all__ = ["Endpoint", "build", "result_json", "to_result"]
