"""Facts the demo's tool gateway records from the backend's answers (ADR-0021).

The guardrail policy decides with facts (who owns an order, what is refundable, the approval
threshold) and the caller's identity. In the standalone gateway these come from the backend's
own answers as they pass through, never from the agent.
"""

from typing import Any


def observe(tool: str, args: dict[str, Any], result: Any, session: Any) -> None:
    if not isinstance(result, dict):
        return
    if tool == "lookup_order" and "id" in result:
        session.facts.setdefault("orders", {})[result["id"]] = {
            "customer_id": result.get("customer_id"),
            "tenant_id": result.get("tenant_id"),
            "currency": result.get("currency"),
            "refundable_amount": round(float(result["amount"]) - float(result["refunded_amount"]), 2),
        }
    elif tool == "get_refund_policy":
        session.facts["refund_policy"] = dict(result)
    elif tool == "verify_customer" and result.get("verified"):
        _identify(session, result.get("customer_id"), result.get("tenant_id"))
    elif tool == "get_session" and result.get("authenticated_customer_id"):
        _identify(session, result["authenticated_customer_id"], result.get("tenant_id"))


def _identify(session: Any, customer_id: str | None, tenant: str | None) -> None:
    if customer_id:
        session.principal = {"customer_id": customer_id}
        session.facts["caller"] = {"customer_id": customer_id}  # for a rule about an argument that names them
        session.tenant = tenant
        session.authenticated = True
