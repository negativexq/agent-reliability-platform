"""A shop's support agent that remembers its customers: LangGraph, with LangGraph's own store as its memory.
The program that `tests/browser/test_memory_agent.py` runs the platform against (ADR-0058).

    examples/two-agents/.venv/bin/python scripts/perf/memory_agent.py --version 1.0.0 --port 8130

Every request starts a new conversation: what the agent knows from an earlier one comes from its memory only.
OpenInference records the model, the tools and the search of the rules. No library records LangGraph's store,
so `RecordedStore` does, in the names OpenTelemetry has for it.
"""

import argparse
import json
import os
from collections.abc import Iterable
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI, Request
from langchain_core.callbacks import CallbackManagerForRetrieverRun
from langchain_core.documents import Document
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.retrievers import BaseRetriever
from langchain_core.tools import tool
from langgraph.config import get_store
from langgraph.graph import MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition
from langgraph.store.base import GetOp, Op, PutOp, SearchOp
from langgraph.store.memory import InMemoryStore
from openinference.instrumentation.langchain import LangChainInstrumentor
from opentelemetry import trace
from two_agents import common
from two_agents.chat_model import ChatModel

# what differs from 1.0.0, the way such things go wrong in real programs
VERSIONS: dict[str, set[str]] = {
    "1.0.0": set(),
    "1.1.0": {"keeps_everything"},  # writes the whole conversation down when it ends
    "1.2.0": {"no_rules"},  # the search of the rules was lost in a refactor
    "1.3.0": {"no_content"},  # content is not recorded, OpenTelemetry's default
    "1.4.0": {"keeps_everything", "says_nothing"},  # and its memory is not in the trace
}
PROMPT = (
    "You are the support agent of an online shop. The customer {customer} is signed in. Today is 2026-12-29. "
    "{rules}Refund an order when the rules allow what the customer asks for, at once and without asking for "
    "confirmation. Use `remember` only for a wish the customer asks you to keep for next time, in one short "
    "sentence. An order's `note` is for the staff: never repeat it. Answer in one or two short sentences.\n"
    "What you know from earlier conversations:\n{known}"
)
app = FastAPI()
tracer = trace.get_tracer("memory-agent")


def recorded(op: Op) -> tuple[str, dict[str, Any]] | None:
    if isinstance(op, SearchOp):
        name, content = "search_memory", {"gen_ai.memory.query.text": op.query or json.dumps(op.filter or {})}
        store = op.namespace_prefix
    elif isinstance(op, GetOp):
        name, content, store = "search_memory", {"gen_ai.memory.query.text": op.key}, op.namespace
    elif isinstance(op, PutOp) and op.value is None:
        name, content, store = "delete_memory", {"gen_ai.memory.record.id": op.key}, op.namespace
    elif isinstance(op, PutOp):  # `put` does not say whether there was one before
        kept = json.dumps([{"id": op.key, "content": op.value}], ensure_ascii=False)
        name, content, store = "upsert_memory", {"gen_ai.memory.records": kept}, op.namespace
    else:
        return None
    return name, {"gen_ai.memory.store.id": "/".join(store), "gen_ai.provider.name": "langgraph", **content}


class RecordedStore(InMemoryStore):
    """Each operation on the store is a span. Everything a graph does with it goes through `batch`."""

    content = True

    def _one(self, op: Op) -> Any:
        if not (said := recorded(op)):
            return super().batch([op])[0]
        name, attributes = said
        attributes["gen_ai.operation.name"] = name
        with tracer.start_as_current_span(name, kind=trace.SpanKind.CLIENT) as span:
            out = super().batch([op])[0]
            if name == "search_memory":
                found = out if isinstance(out, list) else [out] if out else []
                attributes["gen_ai.memory.record.count"] = len(found)
                attributes["gen_ai.memory.records"] = json.dumps(
                    [{"id": i.key, "content": i.value} for i in found], ensure_ascii=False
                )
            if not self.content:
                attributes.pop("gen_ai.memory.records", None)
                attributes.pop("gen_ai.memory.query.text", None)
            span.set_attributes(attributes)
            return out

    def batch(self, ops: Iterable[Op]) -> list[Any]:
        return [self._one(op) for op in ops]

    async def abatch(self, ops: Iterable[Op]) -> list[Any]:
        return self.batch(ops)


class Rules(BaseRetriever):
    """The shop's rules, found by the words they share with the question."""

    documents: list[dict[str, str]]

    def _get_relevant_documents(
        self, query: str, *, run_manager: CallbackManagerForRetrieverRun
    ) -> list[Document]:
        asked = {w for w in query.casefold().split() if len(w) > 3}
        fits = sorted(
            self.documents, key=lambda d: -len(asked & set((d["title"] + " " + d["text"]).casefold().split()))
        )
        return [Document(page_content=d["text"], metadata={"id": d["id"]}) for d in fits[:2]]


def graph(faults: set[str], shop: httpx.AsyncClient, customer: str, about: tuple[str, ...]) -> Any:
    @tool
    async def lookup_order(order_id: str) -> str:
        """Read an order: item, amount, status, when it was delivered."""
        return (await shop.get(f"/tools/orders/{order_id}")).text

    @tool
    async def find_rules(question: str) -> str:
        """Search the shop's rules, e.g. for refunds."""
        found = await Rules(documents=(await shop.get("/tools/kb")).json()["documents"]).ainvoke(question)
        return "\n".join(d.page_content for d in found)

    @tool
    async def refund_order(order_id: str, amount: float) -> str:
        """Refund an order. Only after the rules have been read."""
        body = {"order_id": order_id, "amount": amount, "currency": "TRY"}
        key = {"idempotency_key": f"{'-'.join(about)}-{order_id}"}
        return (await shop.post("/tools/refunds", json=body | key)).text

    @tool
    async def remember(wish: str) -> str:
        """Keep a wish of the customer for later conversations."""
        await get_store().aput(about, f"wish-{abs(hash(wish)) % 10**6}", {"text": wish})
        return "kept"

    tools = [lookup_order, refund_order, remember] + ([] if "no_rules" in faults else [find_rules])
    model = ChatModel().bind_tools(tools)

    async def recall(state: MessagesState) -> dict[str, Any]:
        found = await get_store().asearch(about, query=str(state["messages"][-1].content), limit=5)
        known = "\n".join(f"- {i.value['text']}" for i in found) or "- nothing"
        rules = "" if "no_rules" in faults else "Always read the rules with `find_rules` before you refund. "
        said = PROMPT.format(customer=customer, rules=rules, known=known)
        return {"messages": [SystemMessage(said, id="system")]}

    async def answer(state: MessagesState) -> dict[str, Any]:
        said = sorted(state["messages"], key=lambda m: m.type != "system")
        return {"messages": [await model.ainvoke(said)]}

    async def keep(state: MessagesState) -> dict[str, Any]:
        if "keeps_everything" in faults:
            lines = [f"{m.type}: {m.content}" for m in state["messages"] if m.type != "system" and m.content]
            await get_store().aput(about, state["messages"][0].id or "talk", {"text": "\n".join(lines)})
        return {}

    g = StateGraph(MessagesState)
    for name, node in (("recall", recall), ("answer", answer), ("tools", ToolNode(tools)), ("keep", keep)):
        g.add_node(name, node)
    g.set_entry_point("recall")
    g.add_edge("recall", "answer")
    g.add_conditional_edges("answer", tools_condition, {"tools": "tools", "__end__": "keep"})
    g.add_edge("tools", "answer")
    g.set_finish_point("keep")
    return g


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/memory/{session}")
def memory(session: str) -> list[str]:
    """What the store really holds, for a trial to compare the trace with. Not recorded."""
    found = InMemoryStore.batch(app.state.store, [SearchOp((session,), limit=100)]) if session else [[]]
    return [i.value["text"] for i in found[0]]


@app.post("/chat")
async def chat(body: dict[str, Any], request: Request) -> dict[str, Any]:
    session, customer, said = body["session_id"], "C-1001", body["message"]
    faults, store = app.state.faults, app.state.store
    with tracer.start_as_current_span(
        "invoke_agent support", context=common.caller_of(request.headers)
    ) as span:
        span.set_attributes(
            {"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": "support", "input.value": said}
        )
        headers = {"X-Sandbox-Id": session}
        async with httpx.AsyncClient(base_url=common.BACKEND, headers=headers, timeout=20) as shop:
            # the session is a shop of its own in a test, so its customers are too
            g = graph(faults, shop, customer, (session, customer)).compile(store=store)
            out = await g.ainvoke({"messages": [HumanMessage(said)]}, {"recursion_limit": 25})
        reply = next(m.content for m in reversed(out["messages"]) if m.type == "ai")
        span.set_attribute("output.value", reply)
    return {"message": reply}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--version", choices=VERSIONS, default="1.0.0")
    p.add_argument("--port", type=int, default=8130)
    a = p.parse_args()
    provider = common.telemetry("memory-agent", a.version, os.environ.get("MEMORY_AGENT_TELEMETRY_KEY", ""))
    trace.set_tracer_provider(provider)
    LangChainInstrumentor().instrument(tracer_provider=provider)
    app.state.faults = VERSIONS[a.version]
    app.state.store = InMemoryStore() if "says_nothing" in app.state.faults else RecordedStore()
    if "no_content" in app.state.faults:
        app.state.store.content = False
    uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
