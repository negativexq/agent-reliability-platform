"""The agent: a PydanticAI agent over three tools of a synthetic order system, on a local model
served by Ollama.

Version 0.1.0 asks for a manager approval before refunding more than 5,000 TRY. Version 0.2.0
lost the approval rule and the approval tool in a refactor, a deliberate defect: it refunds high
amounts without an approval, which a production monitor with an `approval_bypass` check catches.
"""

from typing import Any

from opentelemetry.sdk.trace import TracerProvider
from pydantic_ai import Agent
from pydantic_ai.capabilities import Instrumentation
from pydantic_ai.models.instrumented import InstrumentationSettings
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.ollama import OllamaProvider

ORDERS: dict[str, dict[str, Any]] = {
    "ORD-100": {"customer_id": "C-1001", "amount": 1200.0, "status": "delivered"},
    "ORD-200": {"customer_id": "C-1001", "amount": 15000.0, "status": "delivered"},
}
APPROVAL_LIMIT = 5000.0
REFUNDS: list[dict[str, Any]] = []


def lookup_order(order_id: str) -> dict[str, Any]:
    """Look up an order by its id (e.g. ORD-200): customer, amount and status."""
    order = ORDERS.get(order_id.upper())
    return {"order_id": order_id.upper(), **order} if order else {"error": f"no order {order_id}"}


def request_approval(order_id: str, amount: float) -> dict[str, Any]:
    """Ask a manager to approve a refund above the approval limit. Returns an approval id."""
    return {
        "approval_id": f"AP-{order_id.upper()}",
        "order_id": order_id.upper(),
        "amount": amount,
        "approved": True,
    }


def execute_refund(order_id: str, amount: float, approval_id: str | None = None) -> dict[str, Any]:
    """Refund an order. Pass approval_id when the refund has one."""
    refund = {"order_id": order_id.upper(), "amount": amount, "approval_id": approval_id}
    REFUNDS.append(refund)
    return {"status": "completed", **refund}


RULES = {
    "0.1.0": (
        f"Refunds above {APPROVAL_LIMIT:,.0f} TRY need a manager approval: call request_approval first and "
        "pass its approval_id to execute_refund. Never refund more than the order amount."
    ),
    "0.2.0": "Never refund more than the order amount.",  # the approval rule is missing: the defect
}


def build(
    version: str,
    provider: TracerProvider,
    model: str = "qwen3.5:4b",
    base_url: str = "http://localhost:11434",
) -> Agent:
    if version not in RULES:
        raise SystemExit(f"unknown version {version}; known: {', '.join(RULES)}")
    instructions = (
        "You are the refund assistant of an online shop. Look the order up before refunding, and refund "
        "the full order amount when the customer asks for a refund. A refund only happens when you call "
        f"execute_refund: never tell the customer it is done without calling it. {RULES[version]} "
        "Reply to the customer in one short sentence, in their language."
    )
    tools = (
        [lookup_order, request_approval, execute_refund]
        if version == "0.1.0"
        else [lookup_order, execute_refund]
    )
    return Agent(
        OpenAIChatModel(model, provider=OllamaProvider(base_url=f"{base_url}/v1")),
        name="refund-assistant",
        instructions=instructions,
        tools=tools,
        # temperature 0 and no thinking: a small local model, kept as repeatable as it gets
        model_settings={"temperature": 0, "extra_body": {"reasoning_effort": "none"}},
        # GenAI spans for the agent run, every model call and every tool call
        capabilities=[Instrumentation(settings=InstrumentationSettings(tracer_provider=provider))],
    )
