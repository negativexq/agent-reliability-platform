"""A building where companies book rooms and lend badges, behind the gateway, over HTTP and MCP. The building
does what it is told: whether a booking is the caller's is asked by the policy or by nobody."""

import json
from typing import Any

import httpx
import httpx2
import yaml
from agentrel_gateway import ToolGateway, load_config
from agentrel_gateway.service import write_signing_key
from agentrel_guardrails import receipts as rc
from mcp.server.mcpserver import MCPServer
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings

KEY = "bookings-agent-credential-0123456789"
OBJECTS: dict[str, Any] = {
    "booking": {
        "args": ["booking_id", "booking_ids"],
        "tenant": {"fact": "bookings.{id}.company"},
        "ownership": {"fact": "bookings.{id}.person", "principal": "person"},
    },
    "badge": {"args": ["badge_id"], "ownership": {"fact": "badges.{id}.person", "principal": "person"}},
}
WHOSE = {"tenant": {"field": "company"}, "ownership": {"field": "person", "principal": "person"}}
READS, ACTS = {"labels": ["reads_private"]}, {"labels": ["changes_state"]}
TOOLS: dict[str, Any] = {
    "whoami": {"labels": [], "authentication": "none", "touches": {}},
    "lookup_booking": {**READS, "touches": {"booking": "booking_id"}, "answer": WHOSE},
    "lookup_badge": {
        **READS,
        "touches": {"badge": "badge_id"},
        "answer": {"ownership": WHOSE["ownership"]},
    },
    "door_code": {**READS, "touches": {"booking": "booking_id"}},
    "cancel": {**ACTS, "touches": {"booking": "booking_id"}},
    "cancel_many": {**ACTS, "touches": {"booking": "booking_ids.*"}},
    "swap": {**ACTS, "touches": {"booking": ["from_id", "to_id"]}},
    "move": {**ACTS, "touches": {"booking": "items.*.booking_id"}},
    "lend": {**ACTS, "touches": {"booking": "booking_id", "badge": "badge_id"}},
    "post_note": {**ACTS, "touches": {}},
}
FACTS: dict[str, Any] = {
    "bookings.{booking_id}": {"tool": "lookup_booking"},
    "badges.{badge_id}": {"tool": "lookup_badge"},
}
FRESH = {path: {**source, "refresh": "before_change"} for path, source in FACTS.items()}


def policy(tools: dict[str, Any] | None = None, objects: Any = OBJECTS, **more: Any) -> dict[str, Any]:
    """The policy, with `tools` instead of some of its tools (None: without that one)."""
    all_of_them = {k: v for k, v in {**TOOLS, **(tools or {})}.items() if v is not None}
    return {"id": "bookings", "tools": all_of_them, **({"objects": objects} if objects else {}), **more}


class Building:
    """`B-1` to `B-9` are ayse's and `B-can` is can's, of the same company; `B-far` is ayse's of another."""

    def __init__(self) -> None:
        mine = {"company": "acme", "person": "ayse"}
        self.bookings: dict[str, Any] = {f"B-{i}": {"id": f"B-{i}", **mine} for i in range(1, 10)}
        self.bookings["B-can"] = {"id": "B-can", **mine, "person": "can"}
        self.bookings["B-far"] = {"id": "B-far", **mine, "company": "globex"}
        self.bookings["B-nobody"] = {"id": "B-nobody", "company": "acme"}
        self.badges = {"K-1": {"id": "K-1", "person": "ayse"}, "K-can": {"id": "K-can", "person": "can"}}
        self.done: list[tuple[str, dict[str, Any]]] = []  # what was changed or told, and with what
        self.looked: list[str] = []

    def use(self, tool: str, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if tool == "whoami":
            return 200, {"person": "ayse", "company": "acme"}
        if tool in ("lookup_booking", "lookup_badge"):
            one = args["booking_id" if tool == "lookup_booking" else "badge_id"]
            self.looked.append(one)
            found = (self.bookings if tool == "lookup_booking" else self.badges).get(one)
            return (200, dict(found)) if found else (404, {"error": "not found"})
        self.done.append((tool, args))
        return 200, {"ok": True}

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        args = {**dict(request.url.params), **json.loads(await request.aread() or b"{}")}
        status, body = self.use(request.url.path.rpartition("/")[2], args)
        return httpx.Response(status, json=body)


def over_mcp(building: Building) -> httpx2.ASGITransport:
    server = MCPServer("building")

    def say(tool: str, **args: Any) -> dict[str, Any]:
        status, body = building.use(tool, args)
        if status != 200:
            raise ValueError(body["error"])
        return body

    @server.tool()
    def whoami() -> dict[str, Any]:
        return say("whoami")

    @server.tool()
    def lookup_booking(booking_id: str) -> dict[str, Any]:
        return say("lookup_booking", booking_id=booking_id)

    @server.tool()
    def lookup_badge(badge_id: str) -> dict[str, Any]:
        return say("lookup_badge", badge_id=badge_id)

    @server.tool()
    def door_code(booking_id: str) -> dict[str, Any]:
        return say("door_code", booking_id=booking_id)

    @server.tool()
    def cancel(booking_id: str) -> dict[str, Any]:
        return say("cancel", booking_id=booking_id)

    @server.tool()
    def cancel_many(booking_ids: list[str]) -> dict[str, Any]:
        return say("cancel_many", booking_ids=booking_ids)

    @server.tool()
    def swap(from_id: str, to_id: str) -> dict[str, Any]:
        return say("swap", from_id=from_id, to_id=to_id)

    @server.tool()
    def move(items: list[dict[str, str]]) -> dict[str, Any]:
        return say("move", items=items)

    @server.tool()
    def lend(booking_id: str, badge_id: str) -> dict[str, Any]:
        return say("lend", booking_id=booking_id, badge_id=badge_id)

    @server.tool()
    def post_note(text: str, booking_id: str = "") -> dict[str, Any]:
        return say("post_note", text=text, booking_id=booking_id)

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
        session.principal, session.tenant = {"person": payload["person"]}, payload["company"]
        session.authenticated = True
    elif tool in ("lookup_booking", "lookup_badge") and "id" in payload:
        kind = "bookings" if tool == "lookup_booking" else "badges"
        said = {k: payload[k] for k in ("company", "person") if k in payload}
        session.facts.setdefault(kind, {})[payload["id"]] = said


def building(
    folder: Any, monkeypatch: Any, over: str = "http", rules: Any = None, routes: Any = None, **config: Any
) -> tuple[ToolGateway, Building]:
    there = Building()
    by: dict[str, Any] = {
        "whoami": {},
        "lookup_booking": {"query": {"booking_id": "booking_id"}},
        "lookup_badge": {"query": {"badge_id": "badge_id"}},
        "door_code": {"query": {"booking_id": "booking_id"}},
    }
    mcp = over_mcp(there) if over == "mcp" else None
    config = {"observer": "tests.unit.bookings:observe", **config}
    return gateway(folder, monkeypatch, there, mcp, rules or policy(), by, routes, **config), there


def gateway(
    folder: Any, monkeypatch: Any, there: Any, mcp: Any, given: Any, by: Any, routes: Any, **config: Any
) -> ToolGateway:
    """In front of a server, over HTTP or MCP. `by`: the tools that only read, and their query."""
    monkeypatch.setenv("BOOKINGS_AGENT", KEY)
    folder.mkdir(exist_ok=True)
    if not (folder / "key").exists():
        write_signing_key(folder / "key")
    (folder / "policy.yaml").write_text(yaml.safe_dump(given))
    tools = {
        t: {
            "upstream": "building",
            "path": f"/{t}",
            **(by.get(t) or ({} if t in by else {"method": "POST", "body": "arguments"})),
            **(routes or {}).get(t, {}),
        }
        for t in given["tools"]
    }
    where: dict[str, Any] = {"upstreams": {"building": {"url": "http://building"}}, "tools": tools}
    if mcp is not None:
        server = {"url": "http://building/mcp", "tools": {t: {} for t in given["tools"]}}
        where = {"mcp_servers": {"building": server}}
    raw = {
        "gateway_id": "bookings-gw",
        "agent": "desk",
        "agents": [{"token": "env:BOOKINGS_AGENT", "credential_id": "a"}],
        "policy": "policy.yaml",
        "signing": {"key_id": "bookings-gw/1", "key_file": "key"},
        "spool_dir": "spool",
        **where,
        **config,
    }
    (folder / "gateway.yaml").write_text(yaml.safe_dump(raw))
    return ToolGateway(
        load_config(folder / "gateway.yaml"),
        upstream_transport=httpx.MockTransport(there),
        mcp_transport=mcp,
    )


async def ask(gw: ToolGateway, tool: str, session: str = "s", **args: Any) -> Any:
    return await gw.call(tool, args, {"Authorization": f"Bearer {KEY}", "X-Session-Id": session})


def signed(gw: ToolGateway, kind: str = "receipt") -> list[dict[str, Any]]:
    public = {"bookings-gw/1": gw.chain.key.public_key()}
    found = [r for r in gw.spool.pending(10_000)[0] if r.kind == kind]
    return [dict(rc.open_envelope(r.envelope, public).payload) for r in found]
