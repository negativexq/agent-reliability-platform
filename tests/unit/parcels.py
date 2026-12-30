"""Tools that write one record while the next step reads another, behind the gateway: a shop whose orders
always take a new address and whose parcels do so only until the label is printed, and an office that removes
somebody from its directory while the doors go by the badges. Each over HTTP and over MCP."""

import asyncio
import json
import re
from typing import Any

import httpx
import httpx2
import yaml
from agentrel_gateway import ToolGateway, load_config
from agentrel_gateway.service import SAY_RECORD, say_record, write_signing_key
from agentrel_guardrails import receipts as rc
from mcp.server.mcpserver import MCPServer
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings

KEY = "parcels-agent-credential-0123456789"
OLD, NEW = "Lale Caddesi 12, Ankara", "Gul Sokak 5, Izmir"
READS = ("lookup_order", "lookup_shipment", "lookup_badges", "lookup_directory")
SHIPMENT = {
    "tool": "lookup_shipment",
    "args": {"order_id": "order_id"},
    "found": "id",
    "status": {"field": "address", "done": ["{address}"]},
}
PRINTED = {"field": "label_printed", "one_of": ["true"]}


def looks(**more: Any) -> dict[str, Any]:
    """The shipment as the record that decides, and its label as what rules the work out."""
    status = {**SHIPMENT["status"], "failed_if": PRINTED}
    return {**SHIPMENT, "status": status, "decides": True, **more}


class Shop:
    def __init__(self) -> None:
        self.order = {"id": "O-1", "address": OLD}
        self.shipment: dict[str, Any] = {"id": "S-1", "address": OLD, "label_printed": False}
        self.badges: dict[str, Any] = {"person": "can", "badges": [{"active": True}, {"active": True}]}
        self.directory: dict[str, Any] = {"person": "can", "active": True}
        self.writes = True  # whether a change changes the record that the tool itself writes
        self.first_sees: Any = None  # as `sees`, for the order and the directory
        self.says: Any = {}  # what a change answers; a function is asked, and may take its time
        self.sees: Any = None  # instead of the record: an answer, an exception or a function
        self.before_write: Any = None  # what happens between the gateway's check and the change
        self.stuck: set[int] = set()  # the badges that do not hear of it
        self.calls: list[str] = []

    async def use(self, tool: str, args: dict[str, Any]) -> Any:
        self.calls.append(tool)
        if tool in READS:
            first = {"lookup_order": self.order, "lookup_directory": self.directory}
            if (sees := self.first_sees if tool in first else self.sees) is not None:
                return await self._of(sees)
            return {**first, "lookup_shipment": self.shipment}.get(tool, self.badges)
        if self.before_write:
            self.before_write()
        if tool == "change_address":
            if self.writes:
                self.order["address"] = args["address"]
            if not self.shipment["label_printed"]:
                self.shipment["address"] = args["address"]
        else:
            self.directory["active"] = not self.writes
            for i, b in enumerate(self.badges["badges"]):
                b["active"] = i in self.stuck
        return await self._of(self.says)

    @staticmethod
    async def _of(said: Any) -> Any:
        if callable(said):
            said = said()
        if asyncio.iscoroutine(said):
            said = await said
        if isinstance(said, Exception):
            raise said
        return said

    @property
    def changes(self) -> int:
        return sum(t not in READS for t in self.calls)


class Http(httpx.AsyncBaseTransport):
    def __init__(self, shop: Shop) -> None:
        self.shop = shop

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = await request.aread()
        args = json.loads(body) if body else dict(request.url.params)
        said = await self.shop.use(request.url.path.strip("/"), args)
        return said if isinstance(said, httpx.Response) else httpx.Response(200, json=said)


def over_mcp(shop: Shop) -> httpx2.ASGITransport:
    server = MCPServer("shop")

    @server.tool()
    async def lookup_order(order_id: str) -> dict[str, Any]:
        return await shop.use("lookup_order", {})

    @server.tool()
    async def lookup_shipment(order_id: str) -> dict[str, Any]:
        return await shop.use("lookup_shipment", {})

    @server.tool()
    async def lookup_badges(person: str) -> dict[str, Any]:
        return await shop.use("lookup_badges", {})

    @server.tool()
    async def lookup_directory(person: str) -> dict[str, Any]:
        return await shop.use("lookup_directory", {})

    @server.tool()
    async def change_address(order_id: str, address: str, key: str = "") -> dict[str, Any]:
        return await shop.use("change_address", {"address": address})

    @server.tool()
    async def remove_person(person: str) -> dict[str, Any]:
        return await shop.use("remove_person", {})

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
    """`open_for` has the order while its address can still be changed, and nothing afterwards."""
    if tool == "lookup_shipment":
        order = args["order_id"]
        open_for = [order] if payload.get("label_printed") is False else []
        session.facts.setdefault("shipments", {})[order] = {"open_for": open_for}


def as_it_says(tool: str, args: dict[str, Any], payload: Any, session: Any) -> None:
    """What the record says, as it says it: the policy's condition is about that and nothing else."""
    if tool == "lookup_shipment":
        said = {"label_printed": payload.get("label_printed")}
        session.facts.setdefault("shipments", {})[args["order_id"]] = said
    elif tool == "lookup_badges":
        session.facts.setdefault("people", {})[args["person"]] = {"legal_hold": payload.get("legal_hold")}


def parcels(
    folder, monkeypatch, over: str = "http", change: dict[str, Any] | None = None, policy=None, **config
) -> tuple[ToolGateway, Shop]:
    monkeypatch.setenv("PARCELS_AGENT", KEY)
    folder.mkdir(exist_ok=True)
    if not (folder / "key").exists():
        write_signing_key(folder / "key")
    rules: dict[str, Any] = {
        t: {"authentication": "none", "labels": ["reads_private"] if t in READS else ["changes_state"]}
        for t in (*READS, "change_address", "remove_person")
    }
    for tool, more in (policy or {}).items():
        rules[tool] |= more
    totals = {"changes": {"max": 1, "per": "day", "of": {"change_address": "calls"}}}
    given = {"id": "parcels", "tools": rules} | ({"totals": totals} if config.pop("total", False) else {})
    (folder / "policy.yaml").write_text(yaml.safe_dump(given))
    order, person = {"order_id": "order_id"}, {"person": "person"}
    routes: dict[str, Any] = {
        "lookup_order": {"query": order},
        "lookup_shipment": {"query": order},
        "lookup_badges": {"query": person},
        "lookup_directory": {"query": person},
        "change_address": {"method": "POST", "body": "arguments"},
        "remove_person": {"method": "POST", "body": "arguments"},
    }
    tools = {t: {"upstream": "shop", "path": f"/{t}", **r} for t, r in routes.items()}
    if over == "mcp":
        tools = {t: {} for t in routes}
    for tool, more in (change or {}).items():
        tools[tool] |= more
    where: dict[str, Any] = {"upstreams": {"shop": {"url": "http://shop", "timeout_s": 2}}, "tools": tools}
    if over == "mcp":
        where = {"mcp_servers": {"shop": {"url": "http://shop/mcp", "timeout_s": 2, "tools": tools}}}
    raw = {
        "gateway_id": "parcels-gw",
        "agent": "shop",
        "agents": [{"token": "env:PARCELS_AGENT", "credential_id": "a"}],
        "policy": "policy.yaml",
        "signing": {"key_id": "parcels-gw/1", "key_file": "key"},
        "spool_dir": "spool",
        **where,
        **config,
    }
    (folder / "gateway.yaml").write_text(yaml.safe_dump(raw))
    shop = Shop()
    gw = ToolGateway(
        load_config(folder / "gateway.yaml"), upstream_transport=Http(shop), mcp_transport=over_mcp(shop)
    )
    return gw, shop


async def ask(gw: ToolGateway, tool: str = "change_address", session: str = "s", **args: Any) -> Any:
    given = args or {"order_id": "O-1", "address": NEW}
    return await gw.call(tool, given, {"Authorization": f"Bearer {KEY}", "X-Session-Id": session})


def signed(gw: ToolGateway) -> list[dict[str, Any]]:
    public = {"parcels-gw/1": gw.chain.key.public_key()}
    found = [r for r in gw.spool.pending(10_000)[0] if r.kind == "receipt"]
    return [dict(rc.open_envelope(r.envelope, public).payload) for r in found]


def outcomes(gw: ToolGateway) -> list[str]:
    return [p["outcome"] for p in signed(gw) if p.get("kind") == "reconcile"]


def done(gw: ToolGateway) -> list[str]:
    """The addresses of the changes that are signed as done after a lookup, in that order."""
    asked = {p["receipt_id"]: p for p in signed(gw) if p.get("tool") == "change_address"}
    found = [asked[p["reconciles"]] for p in signed(gw) if p.get("outcome") == "committed"]
    return [p["args_preview"]["address"] for p in found]


def words(a: Any) -> str:
    return re.sub(r"\s+", " ", a.headers.get("x-agentrel-note", ""))


def told(outcome: Any, lookup: str = "lookup_shipment", half_done: bool = False) -> str:
    """What the gateway says after it has read a record."""
    return say_record(outcome, lookup, half_done)


def heard(a: Any, lookup: str = "lookup_shipment") -> str:
    """The outcome that the agent was told, or the status if it was told of no record."""
    return next((k for k in SAY_RECORD if told(k, lookup) == words(a)), str(a.status))
