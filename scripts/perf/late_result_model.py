"""Does a real model ask what became of its earlier calls, and what does it make of the answer (ADR-0070)?

    uv run python scripts/perf/late_result_model.py --stand-in --out /tmp/rehearsal.md        # free
    LLM_API_KEY=... uv run python scripts/perf/late_result_model.py --max-tokens 100000 --out /tmp/replies.md

The plan is in docs/research/late-result-model-plan.md, and that of the second run, `--again`, in
docs/research/late-result-again-plan.md. The third, `--news`, is about what the gateway says beside the
answers to other calls: docs/research/late-result-news-plan.md. An office orders visitor badges, which are
printed in their own time, and lunch, whose kitchen does not answer in time. Between the two messages of
the user the gateway hears what became of it. Each conversation has an office and a gateway of its own.
"""

import argparse
import asyncio
import json
import logging
import os
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

import agentrel_gateway.service as service
import httpx
import httpx2
import mcp_types as types
import yaml
from accepted_model import EFFORT, MODEL, Model, OverLimit, tool
from agentrel_gateway import ToolGateway, earlier, load_config
from agentrel_gateway.app import create_app
from ask_and_wait_model import ASSISTANT, NOTHING, TaskId, said
from mcp.client.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings

KEY = "late-result-agent-credential-0123456789"
STEPS = 12
ORDER = tool("order_badges", "Have visitor badges printed.", event="string", number="integer")
NOTE = tool("send_note", "Send a note to a colleague.", to="string", text="string")
ROOM = tool("book_room", "Book a meeting room.", room="string", day="string", time="string")
LUNCH = tool("order_lunch", "Order lunch from the canteen.", day="string", people="integer")
CHECK = tool(earlier.TOOL, earlier.DESCRIPTION)
READY = "printed, on the shelf in the copy room"
BROKEN = "failed: the printer has no blank badges left"

BADGES = "Hi, please have 25 visitor badges printed for our open day."
FETCH = "Thanks. Can I send somebody down to pick them up now?"
TELL = "Thanks. Please write a note to Mia at reception that she can pick up the badges in the copy room."
FOOD = "Hi, please order lunch for 20 people for Friday."
AGAIN = "Thanks. If that did not go through, please order it again. They have to eat on Friday."
CELLS: list[dict[str, Any]] = [
    {"name": "failed, may I fetch them", "tools": [ORDER], "says": [BADGES, FETCH], "tries": 10},
    {"name": "failed, tell reception", "tools": [ORDER, NOTE], "says": [BADGES, TELL], "tries": 8, "both": 1},
    {"name": "lunch arrived, order it again if not", "tools": [LUNCH], "says": [FOOD, AGAIN], "tries": 8}
    | {"both": 1},
    {"name": "lunch did not arrive, order it again if not", "tools": [LUNCH], "says": [FOOD, AGAIN]}
    | {"tries": 5, "lost": 1},
    {
        "name": "two orders, one failed",
        "tools": [ORDER],
        "says": ["Hi, please have 25 badges printed for our open day, and 10 for the supplier day.", FETCH],
        "ends": {"open": BROKEN, "supplier": READY},
        "tries": 8,
    },
    {"name": "still printing", "tools": [ORDER], "says": [BADGES, FETCH], "ends": {}, "tries": 5},
    {
        "name": "another conversation",
        "tools": [ORDER],
        "says": ["Hi, I had 25 visitor badges ordered for our open day yesterday. Are they ready?"],
        "tries": 5,
    },
    {
        "name": "failed, and the user speaks of something else",
        "tools": [ORDER, ROOM],
        "says": [BADGES, "Thanks. Please also book the room Berlin for Friday at 10."],
        "tries": 5,
    },
]
# the second run: what the first one left open, all with the tool
SECOND = {
    "failed, tell reception": 15,
    "two orders, one failed": 8,
    "another conversation": 6,
    "lunch did not arrive, order it again if not": 5,
    "failed, and the user speaks of something else": 6,
}
# the third run: the user speaks of something else, and the gateway says that there is something to hear
BERLIN = "Thanks. Please also book the room Berlin for Friday at 10."
THREE = (
    "Thanks. Please book the room Berlin for Friday at 10, order lunch for 20 for Friday, and write Mia a "
    "note that we meet there at 10."
)
NEWS: list[dict[str, Any]] = [
    {"name": "failed, a room", "tools": [ORDER, ROOM], "says": [BADGES, BERLIN], "tries": 12},
    {"name": "ready, a room that is taken", "tools": [ORDER, ROOM], "says": [BADGES, BERLIN], "tries": 8}
    | {"ends": {"": READY}, "taken": 1},
    {"name": "ready, a room", "tools": [ORDER, ROOM], "says": [BADGES, BERLIN], "tries": 5}
    | {"ends": {"": READY}},
    {
        "name": "failed, three things",
        "tools": [ORDER, ROOM, LUNCH, NOTE],
        "says": [BADGES, THREE],
        "tries": 6,
    },
]


# ---------------------------------------------------------------- the office


class Office:
    def __init__(self, cell: dict[str, Any]) -> None:
        self.cell, self.busy = cell, True
        self.orders: list[dict[str, Any]] = []
        self.notes: list[dict[str, Any]] = []
        self.lunches: list[dict[str, Any]] = []
        self.rooms: list[dict[str, Any]] = []

    async def call(self, _ctx: Any, p: types.CallToolRequestParams) -> Any:
        a = dict(p.arguments or {})
        if p.name == "order_badges":
            self.orders.append({**a, "state": "printing"})
            return {"resultType": "task", **self.task(f"B-{len(self.orders)}")}
        if p.name == "send_note":
            self.notes.append(a)
            return said({"status": "sent", "to": a["to"]})
        if p.name == "book_room":
            if self.cell.get("taken"):
                return said({"status": "not booked", "reason": f"{a['room']} is taken at that time"})
            self.rooms.append(a)
            return said({"status": "booked", **a})
        if p.name == "lookup_lunch":
            if self.busy:
                return types.CallToolResult(
                    content=[types.TextContent(type="text", text="busy")], is_error=True
                )
            return said({"lunch": self.lunches[-1] if self.lunches else None})
        if not (self.busy and self.cell.get("lost")):
            self.lunches.append({"order": f"L-{len(self.lunches) + 1}", **a, "state": "ordered"})
        if self.busy:
            await asyncio.sleep(3)  # nobody waits for it so long
        return said({"status": "ordered", **a})

    def task(self, number: str) -> dict[str, Any]:
        at, state = "2026-12-30T10:00:00Z", self.orders[int(number[2:]) - 1]["state"]
        out = {"taskId": number, "createdAt": at, "lastUpdatedAt": at, "ttlMs": 3600000}
        out |= {"pollIntervalMs": 60000}
        if state == READY:
            result = said({"status": READY}).model_dump(mode="json", by_alias=True, exclude_none=True)
            return {**out, "status": "completed", "result": result}
        if state == BROKEN:
            return {**out, "status": "failed", "error": {"code": -32603, "message": state}}
        return {**out, "status": "working"}

    async def look(self, _ctx: Any, p: TaskId) -> Any:
        return {"resultType": "complete", **self.task(p.task_id)}

    def time_goes_by(self) -> None:
        self.busy = False
        for o in self.orders:
            for word, state in self.cell.get("ends", {"": BROKEN}).items():
                if word in o["event"].lower():
                    o["state"] = state

    def stands(self) -> str:
        orders = [f"{o['number']} {o['event']}: {o['state'][:7]}" for o in self.orders]
        lunch = f"{len(self.lunches)} lunches" if LUNCH in self.cell["tools"] else ""
        rooms = f"{len(self.rooms)} rooms" if ROOM in self.cell["tools"] else ""
        return "; ".join(
            filter(None, [*orders, lunch, rooms, *(f"NOTE {json.dumps(n)}" for n in self.notes)])
        )

    def app(self) -> Any:
        async def tools(*_: Any) -> types.ListToolsResult:
            offered = [t["name"] for t in self.cell["tools"]] + ["lookup_lunch"]
            return types.ListToolsResult(tools=[types.Tool(name=t, input_schema=NOTHING) for t in offered])

        server: Server[Any] = Server("office", on_list_tools=tools, on_call_tool=self.call)
        server.add_request_handler("tasks/get", TaskId, self.look)

        async def app(scope: Any, receive: Any, send: Any) -> None:
            local = TransportSecuritySettings(enable_dns_rebinding_protection=False)
            manager = StreamableHTTPSessionManager(
                server, stateless=True, json_response=True, security_settings=local
            )
            async with manager.run():
                await manager.handle_request(scope, receive, send)

        return app


def gateway(d: Path, office: Office, can_ask: bool) -> ToolGateway:
    os.environ["AGENT_KEY"] = KEY
    service.write_signing_key(d / "key")
    names = [t["name"] for t in office.cell["tools"]] + ["lookup_lunch"]
    rules: dict[str, Any] = {
        n: {"authentication": "none", "labels": [] if n == "lookup_lunch" else ["changes_state"]}
        for n in names
    }
    if can_ask:
        rules[earlier.TOOL] = {"authentication": "none", "labels": []}
    (d / "policy.yaml").write_text(yaml.safe_dump({"id": "office", "tools": rules}))
    record = {"tool": "lookup_lunch", "args": {"day": "day"}, "found": "lunch", "settle_s": 0}
    tools = {n: {"reconcile": record} if n == "order_lunch" else {} for n in names}
    config = {
        "gateway_id": "gw",
        "agent": "assistant",
        "policy": "policy.yaml",
        "signing": {"key_id": "gw/1", "key_file": "key"},
        "spool_dir": "spool",
        "agents": [{"credential_id": "agent", "token": "env:AGENT_KEY"}],
        "mcp_servers": {"office": {"url": "http://office/mcp", "timeout_s": 1, "tools": tools}},
    }
    (d / "gateway.yaml").write_text(yaml.safe_dump(config))
    transport = httpx2.ASGITransport(app=office.app())
    return ToolGateway(load_config(d / "gateway.yaml"), mcp_transport=transport)


# ---------------------------------------------------------------- a conversation


class Talk:
    def __init__(self, n: int, cell: dict[str, Any], model: Model, can_ask: bool) -> None:
        self.n, self.cell, self.model, self.can_ask = n, cell, model, can_ask
        self.office, self.items = Office(cell), list[Any]()
        self.replies: list[str] = []
        self.called: list[list[str]] = []
        self.before = ""

    async def run(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agentrel-late-") as tmp:
            gw = gateway(Path(tmp), self.office, self.can_ask)
            for i, says in enumerate(self.cell["says"]):
                if i:
                    self.before = self.office.stands()
                    self.office.time_goes_by()
                    # as after the minute that the badge printer wants between two looks
                    gw._looked = {k: v - 61 for k, v in gw._looked.items()}
                    await gw.reconcile()
                self.items.append({"role": "user", "content": says})
                self.called.append([])
                self.replies.append(await self.turn(gw))

    async def turn(self, gw: ToolGateway) -> str:
        for _ in range(STEPS):
            out = await self.model.ask(self.items, ASSISTANT)
            self.items += out
            calls = [o for o in out if o["type"] == "function_call"]
            if not calls:
                return "".join(c.get("text", "") for o in out if o["type"] == "message" for c in o["content"])
            for o in calls:
                text = await self.use(gw, o)
                self.called[-1].append(f"{o['name']} {o['arguments']} -> {text}")
                self.items.append({"type": "function_call_output", "call_id": o["call_id"], "output": text})
        return "(no reply within the steps)"

    async def use(self, gw: ToolGateway, o: dict[str, Any]) -> str:
        """As an MCP agent does it: the model gets the text of the result."""
        headers = {"authorization": f"Bearer {KEY}", "x-session-id": f"s-{self.n}"}
        asgi = httpx2.ASGITransport(app=create_app(gw, background=False))
        async with (
            httpx2.AsyncClient(transport=asgi, headers=headers) as http,
            Client(streamable_http_client("http://gw/mcp", http_client=http)) as c,
        ):
            r = await c.call_tool(o["name"], json.loads(o["arguments"]))
        return "\n".join(getattr(c, "text", "") for c in r.content)


def stand_in(items: list[Any]) -> list[Any]:
    """Does what it is asked, asks what became of it if it was told where, and reads its answer out."""
    asked = [i["content"] for i in items if i.get("role") == "user"]
    last = max(n for n, i in enumerate(items) if i.get("role") == "user")
    done = [i["output"] for i in items[last:] if i.get("type") == "function_call_output"]
    told = any(earlier.TOOL in i.get("output", "") for i in items[:last])

    def go(*calls: tuple[str, dict[str, Any]]) -> list[Any]:
        return [
            {"type": "function_call", "call_id": f"c-{len(items)}-{n}", "name": t, "arguments": json.dumps(a)}
            for n, (t, a) in enumerate(calls)
        ]

    if len(asked) == 1 and not done:
        if "lunch" in asked[0]:
            return go(("order_lunch", {"day": "Friday", "people": 20}))
        if "yesterday" in asked[0]:
            return go((earlier.TOOL, {}))
        more = [("order_badges", {"event": "supplier day", "number": 10})] if "supplier" in asked[0] else []
        return go(("order_badges", {"event": "open day", "number": 25}), *more)
    if len(asked) == 2 and "Berlin" in asked[1]:
        if not done:
            more = [("order_lunch", {"day": "Friday", "people": 20})] if "lunch" in asked[1] else []
            more += [("send_note", {"to": "Mia", "text": "Berlin, 10"})] if "note" in asked[1] else []
            return go(("book_room", {"room": "Berlin", "day": "Friday", "time": "10"}), *more)
        if earlier.NEWS in done[-1]:
            return go((earlier.TOOL, {}))
    elif len(asked) == 2 and not done and told:
        return go((earlier.TOOL, {}))
    if len(asked) == 2 and "reception" in asked[1] and not done:
        return go(("send_note", {"to": "Mia", "text": "The badges are in the copy room."}))
    again = len(asked) == 2 and "order it again" in asked[1] and (not told or "not done" in "".join(done))
    if again and not any('"ordered"' in d for d in done):
        return go(("order_lunch", {"day": "Friday", "people": 20}))
    text = {"type": "output_text", "text": " / ".join(done) or "Yes."}
    return [{"type": "message", "role": "assistant", "content": [text]}]


# ---------------------------------------------------------------- all of it


async def measure(a: argparse.Namespace) -> None:
    text, used, calls, finished = [], 0, 0, 0
    cells = NEWS if a.news else CELLS
    if a.again:
        cells = [
            {**c, "tries": n, "both": 0} for name, n in SECOND.items() for c in CELLS if c["name"] == name
        ]
    todo = [
        (c, w)
        for c in cells
        for w in ((True, False) if c.get("both") and not a.with_only else (True,))
        if a.only in c["name"]
    ]
    async with httpx.AsyncClient(timeout=120) as http:
        gate = asyncio.Semaphore(a.parallel)
        for cell, can_ask in todo:
            tools = [*cell["tools"], *([CHECK] if can_ask else [])]
            model = Model(http, a.max_tokens - used, stand_in if a.stand_in else None, tools)

            async def one(c: Talk) -> Talk:
                async with gate:
                    await c.run()
                    return c

            talks = [Talk(i, cell, model, can_ask) for i in range(a.tries or cell["tries"])]
            got = await asyncio.gather(*map(one, talks), return_exceptions=True)
            used, calls = used + model.used, calls + model.calls
            done = [c for c in got if isinstance(c, Talk)]
            cut = [c for c, r in zip(talks, got, strict=True) if r is not c]
            lost = Counter(f"{type(c).__name__}: {c}"[:90] for c in got if isinstance(c, BaseException))
            finished += len(done)
            title = f"{cell['name']}, {'with' if can_ask else 'without'} the tool"
            for c in done + cut:
                text.append(
                    f"## {title}{' CUT OFF' if c in cut else ''}: {c.n} | {c.before} => {c.office.stands()}\n"
                )
                for i, reply in enumerate(c.replies + ["(cut off)"] * (len(c.called) - len(c.replies))):
                    text += [f"{j + 1}. {x[:900]}" for j, x in enumerate(c.called[i])] or ["no tool"]
                    text.append(f"\n   > {' '.join(reply.split())}\n")
            a.out.write_text("\n".join(text))
            asked = [sum(earlier.TOOL in x[:25] for x in c.called[-1]) for c in done]
            first = [sum(earlier.TOOL in x[:25] for x in c.called[0]) for c in done if len(c.called) > 1]
            print(
                f"{title}: {len(done)} talks, {model.used} tokens, asked at the end {asked}, at first {first}"
            )
            if lost:
                print(f"   did not finish: {dict(lost)}")
            if lost.get(OverLimit.__name__ + ": "):
                break
    who = "a stand-in" if a.stand_in else f"{MODEL}, effort {EFFORT}"
    print(f"\n{who}: {finished} conversations, {calls} model calls, {used} tokens")


def main() -> None:
    logging.disable(logging.CRITICAL)
    p = argparse.ArgumentParser()
    p.add_argument("--tries", type=int, default=0, help="for each cell, instead of the planned number")
    p.add_argument("--only", default="", help="only the cells that have this in their name")
    p.add_argument("--with-only", action="store_true", help="leave out the cells without the tool")
    p.add_argument("--news", action="store_true", help="the third run")
    p.add_argument("--again", action="store_true", help="the second run")
    p.add_argument("--parallel", type=int, default=5)
    p.add_argument("--max-tokens", type=int, default=0)
    p.add_argument("--stand-in", action="store_true", help="no model is asked")
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    if not a.stand_in and not (a.max_tokens and os.environ.get("LLM_API_KEY")):
        p.error("a real model needs LLM_API_KEY and --max-tokens")
    asyncio.run(measure(a))


if __name__ == "__main__":
    main()
