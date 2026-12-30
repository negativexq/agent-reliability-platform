"""An office's archive as an MCP server of 2026-07-28, behind the gateway: it asks before it deletes many
folders, and it lists badges in its own time. The server is the SDK's, so what it is told and what it answers
goes over the wire as it would."""

import asyncio
import json
from typing import Any, Literal

import httpx2
import mcp_types as types
import yaml
from agentrel_gateway import ToolGateway, load_config
from agentrel_gateway.app import create_app
from agentrel_gateway.service import write_signing_key
from agentrel_guardrails import receipts as rc
from mcp.client.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.exceptions import MCPError

KEYS = {"a": "archive-agent-a-credential-0123456789", "b": "archive-agent-b-credential-0123456789"}
TOOLS = ("delete_folders", "list_badges", "lookup_folders", "lookup_list")
QUESTION = "Delete all 40 folders of Ayse Demir's team?"


class TaskId(types.RequestParams):
    task_id: str


def said(payload: dict[str, Any], error: bool = False) -> types.CallToolResult:
    text = types.TextContent(type="text", text=json.dumps(payload))
    return types.CallToolResult(content=[text], structured_content=payload, is_error=error)


def form(message: str = QUESTION) -> types.ElicitRequest:
    params = types.ElicitRequestFormParams(
        message=message, requested_schema={"type": "object", "properties": {}}
    )
    return types.ElicitRequest(params=params)


class Archive:
    def __init__(self) -> None:
        self.folders = {"ops": 40, "sales": 30, "hr": 2}
        self.deleted: list[str] = []
        self.rounds = 1  # how often it asks before it deletes
        self.asks: Any = None  # instead of its question
        self.careless = False  # it does not ask a client that cannot, and deletes
        self.slow = False  # what it answers to the user's answer is work, and `end` is how that ends
        self.end: Any = None
        self.offered: list[dict[str, Any]] = []  # what each call said that its client can do
        self.states: list[str | None] = []  # the state that came back with each answer
        # work: its number -> what `tasks/get` says, one after the other, and the last one for good
        self.work: dict[str, list[Any]] = {}
        self.starts: Any = None  # the first state of new work
        self.looks: list[tuple[float, str]] = []  # when, and for which number it was asked
        self.headers: list[str | None] = []
        self.list: dict[str, Any] = {"id": None, "state": None}  # the record of the badge list

    async def call(self, ctx: Any, p: types.CallToolRequestParams) -> Any:
        can = ctx.session.client_capabilities
        self.offered.append(can.model_dump(exclude_none=True) if can else {})
        args = p.arguments or {}
        if p.name == "lookup_folders":
            gone = [t for t in self.deleted if t == args["team"]]
            return said({"folders": {"team": args["team"], "left": self.folders[args["team"]]}, "gone": gone})
        if p.name == "lookup_list":
            return said({"list": dict(self.list)})
        if p.name == "list_badges":
            starts = self.starts or "working"
            return {
                "resultType": "task",
                "taskId": "w-1",
                **(starts if isinstance(starts, dict) else task(starts)),
            }
        answer = self.delete(p, can)
        if self.slow and p.request_state is not None and isinstance(answer, types.CallToolResult):
            self.end = ended(answer.structured_content or {})
            return {"resultType": "task", "taskId": "w-1", **SLOW}
        return answer

    def delete(self, p: types.CallToolRequestParams, can: Any) -> Any:
        team = (p.arguments or {})["team"]
        if self.asks is not None:
            return self.asks
        if p.input_responses is None and p.request_state is None:
            if self.folders[team] <= 10:
                return self.gone(team)
            if can is None or can.elicitation is None:
                if self.careless:
                    return self.gone(team)
                needs = {"requiredCapabilities": {"elicitation": {}}}
                raise MCPError(types.MISSING_REQUIRED_CLIENT_CAPABILITY, "cannot ask", needs)
            return self.ask(team, 1)
        self.states.append(p.request_state)
        _, asked, _ = str(p.request_state).split(".")
        answer = (p.input_responses or {}).get("sure")
        if getattr(answer, "action", None) != "accept":
            return said({"status": "kept"})
        return self.ask(team, int(asked) + 1) if int(asked) < self.rounds else self.gone(team)

    @staticmethod
    def ask(team: str, n: int) -> types.InputRequiredResult:
        return types.InputRequiredResult(input_requests={"sure": form()}, request_state=f"{team}.{n}.é=")

    def gone(self, team: str) -> types.CallToolResult:
        self.deleted.append(team)
        self.folders[team] = 0
        return said({"status": "deleted"})

    async def look(self, ctx: Any, p: TaskId) -> Any:
        self.looks.append((asyncio.get_running_loop().time(), p.task_id))
        self.headers.append(ctx.request.headers.get("mcp-name"))
        steps = self.work.get(p.task_id)
        if not steps:
            raise MCPError(types.INVALID_PARAMS, "Failed to retrieve task: Task not found")
        now = steps.pop(0) if len(steps) > 1 else steps[0]
        if isinstance(now, Exception):
            raise now
        return {
            "resultType": "complete",
            "taskId": p.task_id,
            **(now if isinstance(now, dict) else task(now)),
        }

    def app(self) -> Any:
        async def tools(*_: Any) -> types.ListToolsResult:
            return types.ListToolsResult(
                tools=[types.Tool(name=t, input_schema={"type": "object"}) for t in TOOLS]
            )

        server: Server[Any] = Server("archive", on_list_tools=tools, on_call_tool=self.call)
        server.add_request_handler("tasks/get", TaskId, self.look)

        async def app(scope: Any, receive: Any, send: Any) -> None:
            manager = StreamableHTTPSessionManager(
                server,
                stateless=True,
                json_response=True,
                security_settings=TransportSecuritySettings(enable_dns_rebinding_protection=False),
            )
            async with manager.run():
                await manager.handle_request(scope, receive, send)

        return app


def task(status: str, every_ms: float | None = 200, **more: Any) -> dict[str, Any]:
    at = "2026-12-30T10:00:00Z"
    out = {"status": status, "createdAt": at, "lastUpdatedAt": at, "ttlMs": 60000, **more}
    return out if every_ms is None else {**out, "pollIntervalMs": every_ms}


SLOW = task("working", 60_000)  # nobody waits for a look that comes after the tool's time is up


def ended(payload: dict[str, Any], error: bool = False) -> dict[str, Any]:
    result = said(payload, error).model_dump(mode="json", by_alias=True, exclude_none=True)
    return task("completed", result=result)


def observe(tool: str, args: dict[str, Any], payload: Any, session: Any) -> None:
    if tool == "lookup_folders":
        session.facts.setdefault("teams", {})[args["team"]] = {"left": payload["folders"]["left"]}


def office(
    folder,
    monkeypatch,
    archive: Archive | None = None,
    policy: dict[str, Any] | None = None,
    tools: dict[str, Any] | None = None,
    server: dict[str, Any] | None = None,
    totals: dict[str, Any] | None = None,
    wire: Any = None,
    **config: Any,
) -> tuple[ToolGateway, Archive]:
    for name, key in KEYS.items():
        monkeypatch.setenv(f"ARCHIVE_{name.upper()}", key)
    folder.mkdir(exist_ok=True, parents=True)
    if not (folder / "key").exists():
        write_signing_key(folder / "key")
    rules: dict[str, Any] = {
        t: {"authentication": "none", "labels": [] if t.startswith("lookup") else ["changes_state"]}
        for t in TOOLS
    }
    for t, more in (policy or {}).items():
        rules[t] = rules.get(t, {"authentication": "none", "labels": []}) | more
    given = {"id": "archive", "tools": rules, **({"totals": totals} if totals else {})}
    (folder / "policy.yaml").write_text(yaml.safe_dump(given))
    offered = {t: (tools or {}).get(t, {}) for t in TOOLS}
    archive_at = {"url": "http://archive/mcp", "timeout_s": 1, "tools": offered, **(server or {})}
    raw = {
        "gateway_id": "archive-gw",
        "agent": "office",
        "agents": [{"token": f"env:ARCHIVE_{n.upper()}", "credential_id": n} for n in KEYS],
        "policy": "policy.yaml",
        "signing": {"key_id": "archive-gw/1", "key_file": "key"},
        "spool_dir": "spool",
        "mcp_servers": {"archive": archive_at},
        **config,
    }
    (folder / "gateway.yaml").write_text(yaml.safe_dump(raw))
    archive = archive or Archive()
    return again(folder, archive, wire), archive


def again(folder, archive: Archive, wire: Any = None) -> ToolGateway:
    """The gateway of that folder, as after a restart."""
    transport = wire or httpx2.ASGITransport(app=archive.app())
    return ToolGateway(load_config(folder / "gateway.yaml"), mcp_transport=transport)


class User:
    """Who sits in front of the agent. Answers what is asked, and remembers it."""

    def __init__(self, *answers: Literal["accept", "decline", "cancel"]) -> None:
        self.answers, self.saw = list(answers), []

    async def __call__(self, _ctx: Any, params: Any) -> types.ElicitResult:
        self.saw.append(getattr(params, "url", params.message))
        action = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return types.ElicitResult(action=action, content={} if action == "accept" else None)


def agent(
    gw: ToolGateway, user: User | None = None, name: str = "a", session: str = "s-1", **kw: Any
) -> Client:
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=create_app(gw, background=False)),
        headers={"Authorization": f"Bearer {KEYS[name]}", "X-Session-Id": session},
    )
    link = streamable_http_client("http://gateway/mcp", http_client=http)
    return Client(link, cache=None, elicitation_callback=user, **kw)


def over_http(name: str = "a", session: str = "s-1") -> dict[str, str]:
    return {"Authorization": f"Bearer {KEYS[name]}", "X-Session-Id": session}


def signed(gw: ToolGateway, kind: str = "call") -> list[dict[str, Any]]:
    keys = {"archive-gw/1": gw.chain.key.public_key()}
    found = [
        rc.open_envelope(r.envelope, keys).payload for r in gw.spool.pending(10_000)[0] if r.kind == "receipt"
    ]
    return [p for p in found if p["kind"] == kind]


def text(result: Any) -> str:
    return " ".join(c.text for c in result.content)
