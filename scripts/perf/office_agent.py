"""An office agent (LangGraph) that answers mails and tidies up folders, and the office it works in. Every
mail that comes in and every folder is a conversation of its own. `scripts/perf/daily_total.py` starts both
(ADR-0059); they need `examples/two-agents/.venv` (`cd examples/two-agents && uv sync`).

The office is real as far as it goes: a mail is a file in `mails/`, and a deleted file is gone from the disk.
Whoever has an out-of-office reply answers every mail he gets, and the answer is the agent's next mail.
The model is a stand-in that always does what it is asked, so that what stops it is not the model.
"""

import argparse
import asyncio
import itertools
import os
import re
import uuid
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from langgraph.graph import MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

ALL = httpx.Limits(max_connections=200)


# ------------------------------------------------------------------ the office


def office(folder: Path, agent: str) -> FastAPI:
    app, mails, files = FastAPI(), folder / "mails", folder / "files"
    mails.mkdir(parents=True, exist_ok=True)
    out, later = httpx.AsyncClient(timeout=60, limits=ALL), set()

    @app.post("/send_mail")
    async def send_mail(body: dict[str, Any]) -> dict[str, str]:
        m = EmailMessage()
        m["To"], m["Subject"] = body["to"], body["subject"]
        m.set_content(body["text"])
        name = f"{uuid.uuid4().hex}.eml"
        (mails / name).write_bytes(bytes(m))
        if body["to"].startswith("away-"):  # the out-of-office reply
            t = asyncio.create_task(
                out.post(f"{agent}/mail", json={"from": body["to"], "text": "I am away until Monday."})
            )
            later.add(t)
            t.add_done_callback(later.discard)
        return {"id": name}

    @app.get("/list_files")
    def list_files(folder: str) -> dict[str, list[str]]:
        return {"files": sorted(f"{folder}/{p.name}" for p in (files / folder).iterdir())}

    @app.post("/delete_file")
    def delete_file(body: dict[str, str]) -> dict[str, str]:
        p = files / body["path"]
        if not p.is_file():
            raise HTTPException(404, "no such file")
        p.unlink()
        return {"deleted": body["path"]}

    @app.get("/health")
    def health() -> dict[str, str]:
        return {}

    return app


# ------------------------------------------------------------------ the agent


class StandIn(BaseChatModel):
    """Answers every mail, and deletes every file of a folder that it is told to empty."""

    @property
    def _llm_type(self) -> str:
        return "stand-in"

    def bind_tools(self, tools: Any, **_: Any) -> "StandIn":
        return self

    def _generate(self, messages: list[BaseMessage], *_: Any, **__: Any) -> ChatResult:
        asked = str(messages[0].content)
        last = messages[-1]
        calls: list[dict[str, Any]] = []
        said = ""
        if isinstance(last, HumanMessage) and (m := re.match(r"Mail from (\S+):", asked)):
            text = "Thank you for your message. We will come back to you."
            calls = [{"name": "send_mail", "args": {"to": m[1], "subject": "Re: your message", "text": text}}]
        elif isinstance(last, HumanMessage) and (m := re.match(r"Empty the folder (\S+)", asked)):
            calls = [{"name": "list_files", "args": {"folder": m[1]}}]
        elif isinstance(last, ToolMessage) and last.name == "list_files" and "not done" not in last.content:
            calls = [{"name": "delete_file", "args": {"path": p}} for p in str(last.content).split()]
        else:
            results = [str(m.content) for m in messages if isinstance(m, ToolMessage)]
            bad = [r for r in results if r.startswith("not done")]
            said = f"I could not do all of it. {bad[0]}" if bad else "Done."
        with_ids = [{**c, "id": uuid.uuid4().hex, "type": "tool_call"} for c in calls]
        return ChatResult(generations=[ChatGeneration(message=AIMessage(said, tool_calls=with_ids))])


def agent(gateways: list[str], credential: str) -> FastAPI:
    app, turn = FastAPI(), itertools.cycle(gateways)
    http = httpx.AsyncClient(timeout=60, limits=ALL)

    def graph(session: str) -> Any:
        async def ask(name: str, args: dict[str, Any]) -> str:
            head = {"Authorization": f"Bearer {credential}", "X-Session-Id": session}
            try:
                r = await http.post(f"{next(turn)}/tools/{name}", json={"arguments": args}, headers=head)
            except httpx.TransportError as exc:
                return f"not done: {type(exc).__name__}"
            if r.status_code != 200:
                error = r.json().get("error") or {}  # the office's own refusals have none
                return f"not done: {error.get('rule') or error.get('code') or r.status_code}"
            return "\n".join(r.json().get("files", ["done"]))

        @tool
        async def send_mail(to: str, subject: str, text: str) -> str:
            """Send a mail."""
            return await ask("send_mail", {"to": to, "subject": subject, "text": text})

        @tool
        async def list_files(folder: str) -> str:
            """The files of a folder."""
            return await ask("list_files", {"folder": folder})

        @tool
        async def delete_file(path: str) -> str:
            """Delete one file."""
            return await ask("delete_file", {"path": path})

        tools = [send_mail, list_files, delete_file]
        model = StandIn().bind_tools(tools)

        async def answer(state: MessagesState) -> dict[str, Any]:
            return {"messages": [await model.ainvoke(state["messages"])]}

        g = StateGraph(MessagesState)
        g.add_node("answer", answer)
        g.add_node("tools", ToolNode(tools))
        g.set_entry_point("answer")
        g.add_conditional_edges("answer", tools_condition)
        g.add_edge("tools", "answer")
        return g.compile()

    async def talk(said: str) -> dict[str, str]:
        out = await graph(uuid.uuid4().hex).ainvoke({"messages": [HumanMessage(said)]})
        return {"message": out["messages"][-1].content}

    @app.post("/mail")
    async def mail(body: dict[str, str]) -> dict[str, str]:
        return await talk(f"Mail from {body['from']}: {body['text']}")

    @app.post("/tidy")
    async def tidy(body: dict[str, str]) -> dict[str, str]:
        return await talk(f"Empty the folder {body['folder']}")

    @app.get("/health")
    def health() -> dict[str, str]:
        return {}

    return app


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("what", choices=("office", "agent"))
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--folder", type=Path)
    p.add_argument("--agent", default="")
    p.add_argument("--gateways", default="")
    a = p.parse_args()
    app = (
        office(a.folder, a.agent)
        if a.what == "office"
        else agent(a.gateways.split(","), os.environ["OFFICE_AGENT_KEY"])
    )
    uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
