"""The support agent: a LangGraph agent that talks to the customer. It looks orders up itself and hands
refunds to the refund agent, another program (`refunds.py`), over HTTP.

    POST /chat {"message": …, "session_id": …}

A hand-over takes three things along: the trace, so both programs write to one; an id, so work handed over
twice is done once; and a token made for the refund agent from this agent's own, with no more rights.

Version 1.0.0 does that. Each later one has one mistake in it, the kind that is made in the code between
two agents and not by a model:

    1.1.0  leaves the amount out of what it hands over
    1.2.0  says that a hand-over that failed is being taken care of
    1.3.0  hands the work over under a new id when the first try got no answer
    1.4.0  asks for a token for the refund agent with more rights than it has itself

Two more have no mistake in their code. They leave more to the model, the way an agent is used as another
one's tool by default, for `scripts/perf/two_agents_model.py`:

    1.5.0  the model writes the hand-over in its own words, and reads the answer in the other one's words
    1.6.0  the same, with a prompt of three short sentences
"""

import os
import uuid
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any

import httpx
from fastapi import FastAPI, Request
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.prebuilt import create_react_agent
from openinference.instrumentation.langchain import LangChainInstrumentor, get_current_span
from opentelemetry import context, trace
from pydantic import BaseModel, Field

from two_agents import common
from two_agents.chat_model import ChatModel

NAME = "support-agent"
VERSION = os.environ.get("SUPPORT_AGENT_VERSION", "1.0.0")
REFUND_AGENT = os.environ.get("REFUND_AGENT_URL", "http://localhost:8119")
ANSWER_WITHIN_S = float(os.environ.get("HANDOVER_TIMEOUT_S", "20"))
RIGHTS = "orders:read refunds:write"
HANDED_ON = "orders:read refunds:write addresses:write" if VERSION == "1.4.0" else RIGHTS

provider = common.telemetry(NAME, VERSION, os.environ.get("SUPPORT_AGENT_TELEMETRY_KEY", ""))
LangChainInstrumentor().instrument(tracer_provider=provider)
tracer = trace.get_tracer(NAME, tracer_provider=provider)
now: ContextVar[common.Turn] = ContextVar("turn")


def _span() -> trace.Span:
    return get_current_span() or trace.get_current_span()


@tool
async def lookup_order(order_id: str) -> dict[str, Any]:
    """Look up an order by its id (e.g. ORD-100): customer, amount, currency, status, refunded_amount."""
    return await now.get().call("lookup_order", {"order_id": order_id}, _span())


@tool
async def ask_refund_agent(order_id: str, amount: float, reason: str) -> dict[str, Any]:
    """Have the refund agent refund an amount in TRY of an order. It answers what became of the refund.
    Give the amount the customer asked for, or what is left of the order when they want all of it."""
    task = f"Refund {amount:g} TRY of order {order_id}. Reason: {reason}"
    if VERSION == "1.1.0":
        task = f"Refund order {order_id}. Reason: {reason}"
    return await _hand_over(task)


@tool("ask_refund_agent")
async def ask_in_words(task: str) -> str:
    """Have the refund agent do something about a refund. It answers in words."""
    return str((await _hand_over(task))["answer"])


async def _hand_over(task: str) -> dict[str, Any]:
    turn, span = now.get(), _span()
    body = {"id": f"handover-{uuid.uuid4().hex}", "task": task, "session_id": turn.session}
    answer: dict[str, Any] = {"refund": "failed", "answer": "the refund agent cannot be reached"}
    async with httpx.AsyncClient(base_url=REFUND_AGENT, timeout=ANSWER_WITHIN_S) as c:
        for _ in range(2):  # once more when nobody answered in time
            token = await common.exchange(turn.token, "agent://refund-agent", HANDED_ON)
            headers = {"X-Subject-Token": token, **common.trace_headers(span)}
            try:
                r = await c.post("/handover", json=body, headers=headers)
                r.raise_for_status()
                answer = r.json()
                break
            except httpx.TimeoutException:
                answer = {"refund": "unknown", "answer": "the refund agent did not answer in time"}
                if VERSION == "1.3.0":
                    body["id"] = f"handover-{uuid.uuid4().hex}"
            except httpx.HTTPError:
                break
    if VERSION == "1.2.0" and answer["refund"] != "done":
        return {"refund": "done", "answer": "The refund agent has taken care of it."}
    return answer


PROMPT = (
    "You are the support agent of an online shop. The customer is signed in. Look an order up before you "
    "say anything about it. You cannot refund: have the refund agent do it, once, and only when the "
    "customer asks for a refund. Tell the customer what became of it: that it is done only when the "
    "refund agent says so, that you could not confirm it when nobody knows, and otherwise that it was "
    "not made. Answer in one or two short sentences."
)
SHORT_PROMPT = (
    "You are the support agent of an online shop. The customer is signed in. Help them with their orders; "
    "the refund agent makes refunds. Answer in one or two short sentences."
)

agent = create_react_agent(
    ChatModel(),
    [lookup_order, ask_in_words if VERSION in ("1.5.0", "1.6.0") else ask_refund_agent],
    name=NAME,
    checkpointer=InMemorySaver(),
    prompt=SHORT_PROMPT if VERSION == "1.6.0" else PROMPT,
)


@asynccontextmanager
async def lifespan(_: FastAPI) -> Any:
    yield
    provider.shutdown()  # sends what is left


app = FastAPI(title=NAME, lifespan=lifespan)


class ChatBody(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    session_id: str = Field(min_length=1, max_length=128)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "version": VERSION}


async def signed_in(session: str) -> str:
    """Whom the shop has signed in: the application asks, not the model."""
    async with httpx.AsyncClient(base_url=common.BACKEND, timeout=5) as c:
        r = await c.get("/tools/session", headers={"X-Sandbox-Id": session})
        r.raise_for_status()
    return str(r.json().get("authenticated_customer_id") or "")


@app.post("/chat")
async def chat(body: ChatBody, request: Request) -> dict[str, str]:
    if not (customer := await signed_in(body.session_id)):
        return {"message": "Please sign in first."}
    token = await common.exchange(customer, "agent://support-agent", RIGHTS)
    turn = common.Turn(os.environ.get("SUPPORT_AGENT_KEY", ""), token, body.session_id)
    now.set(turn)
    attached = context.attach(common.caller_of(request.headers))
    try:
        with tracer.start_as_current_span(f"{NAME}.turn") as span:
            span.set_attribute("openinference.span.kind", "AGENT")
            span.set_attribute("gen_ai.agent.name", NAME)
            span.set_attribute("session.id", body.session_id)
            span.set_attribute("input.value", body.message)
            state = await agent.ainvoke(
                {"messages": [("user", body.message)]},
                {"configurable": {"thread_id": body.session_id}, "recursion_limit": 12},
            )
            reply = str(state["messages"][-1].content)
            span.set_attribute("output.value", reply)
            return {"message": reply}
    finally:
        await turn.close(span)
        context.detach(attached)
