"""An issue tracker, behind the gateway, over HTTP and MCP. Every repository counts its issues from 1, so a
number alone is an issue in each of them. The tracker does what it is told."""

import json
from typing import Any

import httpx
import httpx2
from agentrel_gateway import ToolGateway
from mcp.server.mcpserver import MCPServer
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings

from tests.unit.bookings import ACTS, READS, gateway

PARTS = ["owner", "repo", "issue_number"]
ISSUE: dict[str, Any] = {
    "id": PARTS,
    "args": ["issue_number", "issue_numbers"],
    "ownership": {"fact": "issues.{owner}.{repo}.{issue_number}.author", "principal": "person"},
}
BY_NUMBER: dict[str, Any] = {
    "args": ["issue_number", "issue_numbers"],
    "ownership": {"fact": "issues.{id}.author", "principal": "person"},
}


def form(*names: str, **more: Any) -> dict[str, Any]:
    """The schema of a tool that demands all of these and takes nothing else."""
    said = {**{n: {"type": "integer" if n.endswith("number") else "string"} for n in names}, **more}
    return {"type": "object", "properties": said, "required": [*said], "additionalProperties": False}


OTHER = {"owner": "related_owner", "repo": "related_repo", "issue_number": "related_issue_number"}
ENTRY = {p: f"items.*.{p}" for p in PARTS}
TOOLS: dict[str, Any] = {
    "whoami": {"labels": [], "authentication": "none", "touches": {}, "arguments": form()},
    "get_issue": {
        **READS,
        "touches": {"issue": "issue_number"},
        "arguments": form(*PARTS),
        "answer": {"ownership": {"field": "author", "principal": "person"}},
    },
    "close_issue": {**ACTS, "touches": {"issue": "issue_number"}, "arguments": form(*PARTS)},
    "link_issue": {
        **ACTS,
        "touches": {"issue": ["issue_number", OTHER]},
        "arguments": form(*PARTS, *OTHER.values()),
    },
    "close_many": {
        **ACTS,
        "touches": {"issue": "issue_numbers.*"},
        "arguments": form("owner", "repo", issue_numbers={"type": "array", "items": {"type": "integer"}}),
    },
    "move_many": {
        **ACTS,
        "touches": {"issue": ENTRY},
        "arguments": form("to", items={"type": "array", "items": form(*PARTS)}),
    },
}
FACTS: dict[str, Any] = {"issues.{owner}.{repo}.{issue_number}": {"tool": "get_issue"}}
FRESH = {path: {**source, "refresh": "before_change"} for path, source in FACTS.items()}


def policy(
    tools: dict[str, Any] | None = None, issue: Any = ISSUE, objects: Any = None, **more: Any
) -> dict[str, Any]:
    all_of_them = {k: v for k, v in {**TOOLS, **(tools or {})}.items() if v is not None}
    return {"id": "tracker", "tools": all_of_them, "objects": {"issue": issue, **(objects or {})}, **more}


class Tracker:
    """`acme/web` 1 to 9 are ayse's and 12 is can's. In `acme/api` it is the other way round."""

    def __init__(self) -> None:
        self.authors: dict[tuple[str, str, str], str] = {
            **{("acme", "web", str(n)): "ayse" for n in range(1, 10)},
            ("acme", "web", "12"): "can",
            ("acme", "api", "12"): "ayse",
            ("acme", "api", "1"): "can",
            ("other", "web", "1"): "can",
            ("acme", "next.js", "1"): "ayse",
        }
        self.done: list[tuple[str, dict[str, Any]]] = []
        self.looked: list[tuple[str, str, str]] = []

    def use(self, tool: str, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if tool == "whoami":
            return 200, {"person": "ayse"}
        if tool == "get_issue":
            one = (str(args["owner"]), str(args["repo"]), str(args["issue_number"]))
            self.looked.append(one)
            author = self.authors.get(one)
            said = {**dict(zip(PARTS, one, strict=True)), "author": author}
            return (200, said) if author else (404, {"error": "not found"})
        self.done.append((tool, args))
        return 200, {"ok": True}

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        args = {**dict(request.url.params), **json.loads(await request.aread() or b"{}")}
        status, body = self.use(request.url.path.rpartition("/")[2], args)
        return httpx.Response(status, json=body)


def over_mcp(tracker: Tracker) -> httpx2.ASGITransport:
    server = MCPServer("tracker")

    def say(tool: str, **args: Any) -> dict[str, Any]:
        status, body = tracker.use(tool, args)
        if status != 200:
            raise ValueError(body["error"])
        return body

    @server.tool()
    def whoami() -> dict[str, Any]:
        return say("whoami")

    @server.tool()
    def get_issue(owner: str, repo: str, issue_number: int) -> dict[str, Any]:
        return say("get_issue", owner=owner, repo=repo, issue_number=issue_number)

    @server.tool()
    def close_issue(owner: str, repo: str, issue_number: int) -> dict[str, Any]:
        return say("close_issue", owner=owner, repo=repo, issue_number=issue_number)

    @server.tool()
    def link_issue(
        owner: str,
        repo: str,
        issue_number: int,
        related_owner: str,
        related_repo: str,
        related_issue_number: int,
    ) -> dict[str, Any]:
        return say("link_issue", issue_number=issue_number, related=related_issue_number)

    @server.tool()
    def close_many(owner: str, repo: str, issue_numbers: list[int]) -> dict[str, Any]:
        return say("close_many", owner=owner, repo=repo, issue_numbers=issue_numbers)

    @server.tool()
    def move_many(items: list[dict[str, Any]], to: str) -> dict[str, Any]:
        return say("move_many", items=items, to=to)

    async def app(scope: Any, receive: Any, send: Any) -> None:
        manager = StreamableHTTPSessionManager(
            server._lowlevel_server,
            stateless=True,
            json_response=True,
            security_settings=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )
        async with manager.run():
            await manager.handle_request(scope, receive, send)

    return httpx2.ASGITransport(app=app)


def observe(tool: str, args: dict[str, Any], payload: Any, session: Any) -> None:
    if tool == "whoami":
        session.principal, session.tenant = {"person": payload["person"]}, "acme"
        session.authenticated = True
    elif tool == "get_issue" and "author" in payload:
        at = session.facts.setdefault("issues", {})
        for part in ("owner", "repo"):
            at = at.setdefault(payload[part], {})
        at[payload["issue_number"]] = {"author": payload["author"]}


def observe_by_number(tool: str, args: dict[str, Any], payload: Any, session: Any) -> None:
    """The same, by somebody who thought that a number is enough."""
    if tool == "get_issue" and "author" in payload:
        session.facts.setdefault("issues", {})[payload["issue_number"]] = {"author": payload["author"]}
    else:
        observe(tool, args, payload, session)


def tracking(
    folder: Any, monkeypatch: Any, over: str = "http", rules: Any = None, routes: Any = None, **config: Any
) -> tuple[ToolGateway, Tracker]:
    there = Tracker()
    by: dict[str, Any] = {"whoami": {}, "get_issue": {"query": {p: p for p in PARTS}}}
    mcp = over_mcp(there) if over == "mcp" else None
    config = {"observer": "tests.unit.tracker:observe", "facts": FACTS, **config}
    return gateway(folder, monkeypatch, there, mcp, rules or policy(), by, routes, **config), there
