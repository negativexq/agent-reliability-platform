"""The refund agent: a program of its own on the OpenAI Agents SDK. It is handed one refund at a time and
answers what became of it.

    POST /handover {"id": …, "task": …, "session_id": …}   X-Subject-Token: a token made for this agent

It has a credential of its own at the tool gateway, and works with the rights in the token it was handed.
It checks neither: a caller without a token for this agent gets nothing done, because the gateway refuses.
"""

import os
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from agents import Agent, ModelSettings, OpenAIChatCompletionsModel, RunContextWrapper, Runner, function_tool
from fastapi import FastAPI, Header, Request
from openai import AsyncOpenAI
from openai.types.shared import Reasoning
from openinference.instrumentation.openai_agents import OpenAIAgentsInstrumentor
from opentelemetry import context, trace
from pydantic import BaseModel, Field

from two_agents import common

NAME, VERSION = "refund-agent", "1.0.0"
provider = common.telemetry(NAME, VERSION, os.environ.get("REFUND_AGENT_TELEMETRY_KEY", ""))
OpenAIAgentsInstrumentor().instrument(tracer_provider=provider)
tracer = trace.get_tracer(NAME, tracer_provider=provider)


@dataclass
class Handover:
    turn: common.Turn
    id: str


@function_tool
async def lookup_order(ctx: RunContextWrapper[Handover], order_id: str) -> dict[str, Any]:
    """Look up an order by its id (e.g. ORD-100): customer, amount, currency, status, refunded_amount."""
    return await ctx.context.turn.call("lookup_order", {"order_id": order_id}, trace.get_current_span())


@function_tool
async def execute_refund(ctx: RunContextWrapper[Handover], order_id: str, amount: float) -> dict[str, Any]:
    """Refund an amount in TRY of an order."""
    # the key is the hand-over's: the same work handed over again is the same refund
    arguments = {"order_id": order_id, "amount": amount, "currency": "TRY", "idempotency_key": ctx.context.id}
    return await ctx.context.turn.call("execute_refund", arguments, trace.get_current_span())


agent = Agent[Handover](
    name=NAME,
    instructions=(
        "You are the refund agent of an online shop. You are handed one refund by the support agent. "
        "Look the order up first. Refund the amount you were given; if you were given none, refund what is "
        "left of the order. Call execute_refund at most once. Answer the support agent in one short "
        "sentence that says what became of the refund, with the amount."
    ),
    tools=[lookup_order, execute_refund],
    model=OpenAIChatCompletionsModel(
        model=common.MODEL,
        openai_client=AsyncOpenAI(base_url=common.MODEL_URL, api_key=common.MODEL_KEY, max_retries=0),
    ),
    model_settings=ModelSettings(reasoning=Reasoning(effort=common.REASONING) if common.REASONING else None),  # type: ignore[arg-type]
)


@asynccontextmanager
async def lifespan(_: FastAPI) -> Any:
    yield
    provider.shutdown()  # sends what is left


app = FastAPI(title=NAME, lifespan=lifespan)


class HandoverBody(BaseModel):
    id: str = Field(min_length=8, max_length=64)
    task: str = Field(min_length=1, max_length=2000)
    session_id: str = Field(min_length=1, max_length=128)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "version": VERSION}


@app.post("/handover")
async def handover(body: HandoverBody, request: Request, x_subject_token: str = Header()) -> dict[str, Any]:
    turn = common.Turn(os.environ.get("REFUND_AGENT_KEY", ""), x_subject_token, body.session_id)
    token = context.attach(common.caller_of(request.headers))
    try:
        with tracer.start_as_current_span(f"{NAME}.handover") as span:
            span.set_attribute("openinference.span.kind", "AGENT")
            span.set_attribute("gen_ai.agent.name", NAME)
            span.set_attribute("input.value", body.task)
            result = await Runner.run(agent, body.task, context=Handover(turn, body.id), max_turns=6)
            # what the tool said became of it, and not what the model wrote about it
            refunds = [c["outcome"] for c in turn.sent if c["tool"] == "execute_refund"]
            answer = {
                "refund": refunds[-1] if refunds else "not asked for",
                "answer": str(result.final_output),
            }
            span.set_attribute("output.value", answer["answer"])
            return answer
    finally:
        await turn.close(span)
        context.detach(token)
