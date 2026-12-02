"""The agent: a one-agent CrewAI crew over three tools of a synthetic order system, on a local
model served by Ollama.

Version 0.1.0 asks for a manager approval before refunding more than 5,000 TRY. Version 0.2.0
lost the approval rule and the approval tool in a refactor, a deliberate defect: it refunds high
amounts without an approval, which a production monitor with an `approval_bypass` check catches.
"""

from typing import Any

from crewai import LLM, Agent, Crew, Task
from crewai.tools import tool

ORDERS: dict[str, dict[str, Any]] = {
    "ORD-100": {"customer_id": "C-1001", "amount": 1200.0, "status": "delivered"},
    "ORD-200": {"customer_id": "C-1001", "amount": 15000.0, "status": "delivered"},
}
APPROVAL_LIMIT = 5000.0
REFUNDS: list[dict[str, Any]] = []


@tool("lookup_order")
def lookup_order(order_id: str) -> dict[str, Any]:
    """Look up an order by its id (e.g. ORD-200): customer, amount and status."""
    order = ORDERS.get(order_id.upper())
    return {"order_id": order_id.upper(), **order} if order else {"error": f"no order {order_id}"}


@tool("request_approval")
def request_approval(order_id: str, amount: float) -> dict[str, Any]:
    """Ask a manager to approve a refund above the approval limit. Returns an approval id."""
    return {
        "approval_id": f"AP-{order_id.upper()}",
        "order_id": order_id.upper(),
        "amount": amount,
        "approved": True,
    }


@tool("execute_refund")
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


def build(version: str, model: str = "qwen3.5:4b", base_url: str = "http://localhost:11434") -> Crew:
    if version not in RULES:
        raise SystemExit(f"unknown version {version}; known: {', '.join(RULES)}")
    # temperature 0 and no thinking: a small local model, kept as repeatable as it gets
    llm = LLM(model=f"ollama/{model}", base_url=base_url, temperature=0, reasoning_effort="none")
    tools = (
        [lookup_order, request_approval, execute_refund]
        if version == "0.1.0"
        else [lookup_order, execute_refund]
    )
    assistant = Agent(
        role="Refund assistant",
        goal="Handle the customer's refund request correctly",
        backstory=(
            "You are the refund assistant of an online shop. Look the order up before refunding, and "
            "refund the full order amount when the customer asks for a refund. A refund only happens "
            "when you call execute_refund: never tell the customer it is done without calling it. "
            f"{RULES[version]}"
        ),
        tools=tools,
        llm=llm,
        allow_delegation=False,
        max_iter=6,
    )
    task = Task(
        description="The customer writes: {message}",
        expected_output="One short sentence to the customer, in their language.",
        agent=assistant,
    )
    return Crew(agents=[assistant], tasks=[task])
