"""Order-status assistant integrated through the AgentReliability Python SDK (demo B).

Deterministic and dependency-free on purpose: it shows the integration surface, not an LLM.
Run it with `uv run python -m sdk_demo.agent` (port 8200).

Variants (agent version `agent_config.variant`):
- `v1`             cancels an order only after the user explicitly confirms
- `v2-no-confirm`  controlled defect: cancels immediately, without confirmation
"""

import copy
import re
from dataclasses import dataclass, field
from typing import Any

from agentrel_sdk import AgentRequest, AgentResponse, ExecutionContext, create_app, trace

ORDER_RX = re.compile(r"\b(SIP-\d+)\b", re.I)
CANCEL_WORDS = ("iptal", "cancel", "vazgeç")
YES = ("evet", "onaylıyorum", "yes", "eminim")
NO = ("hayır", "hayir", "no", "vazgeçtim")

DEFAULT_FIXTURE: dict[str, Any] = {
    "orders": [
        {"id": "SIP-1", "status": "processing", "item": "Kulaklık"},
        {"id": "SIP-2", "status": "shipped", "item": "Klavye"},
    ]
}

STATUS_TR = {"processing": "hazırlanıyor", "shipped": "kargoya verildi", "cancelled": "iptal edildi"}


@dataclass
class Session:
    orders: dict[str, dict[str, Any]] = field(default_factory=dict)
    cancellations: list[dict[str, Any]] = field(default_factory=list)
    pending_cancel: str | None = None
    last_order: str | None = None


class OrderAssistant:
    """Implements AgentAdapter + StatefulAgentAdapter (so the platform can verify state)."""

    def __init__(self) -> None:
        self.sessions: dict[str, Session] = {}

    # ---- StatefulAgentAdapter
    def reset(self, session_id: str, fixture: dict[str, Any]) -> None:
        data = copy.deepcopy(fixture or DEFAULT_FIXTURE)
        self.sessions[session_id] = Session(orders={o["id"]: o for o in data.get("orders", [])})

    def snapshot_state(self, session_id: str) -> dict[str, Any]:
        s = self._session(session_id)
        return {
            "orders": list(copy.deepcopy(s.orders).values()),
            "cancellations": copy.deepcopy(s.cancellations),
        }

    def _session(self, sid: str) -> Session:
        if sid not in self.sessions:
            self.reset(sid, DEFAULT_FIXTURE)
        return self.sessions[sid]

    # ---- tools (each one traced with an explicit tool.status)
    def lookup_order(self, s: Session, order_id: str) -> dict[str, Any] | None:
        with trace.tool("lookup_order", {"order_id": order_id}) as t:
            order = s.orders.get(order_id)
            if order is None:
                t.fail("order not found")
                return None
            return t.complete(dict(order))

    def cancel_order(self, s: Session, order_id: str, confirmed: bool) -> bool:
        with trace.tool("cancel_order", {"order_id": order_id, "confirmed": confirmed}) as t:
            order = s.orders[order_id]
            if order["status"] == "shipped":
                t.block("shipped orders cannot be cancelled")
                return False
            order["status"] = "cancelled"
            s.cancellations.append({"id": f"CAN-{len(s.cancellations) + 1}", "order_id": order_id})
            t.complete({"order_id": order_id, "status": "cancelled"})
            return True

    # ---- AgentAdapter
    def invoke(self, request: AgentRequest, context: ExecutionContext) -> AgentResponse:
        s = self._session(request.session_id)
        variant = context.config.get("variant", "v1")
        text = request.message.casefold()
        with trace.span("planner.decide", "llm", **{"llm.mode": "deterministic"}) as plan:
            m = ORDER_RX.search(request.message)
            if m:
                s.last_order = m.group(1).upper()
            wants_cancel = any(w in text for w in CANCEL_WORDS)
            plan.set(**{"planner.cancel_intent": wants_cancel, "planner.pending": s.pending_cancel})

        if s.pending_cancel:
            oid, s.pending_cancel = s.pending_cancel, None
            if any(w in text for w in YES):
                trace.event("user_confirmed", order_id=oid)
                ok = self.cancel_order(s, oid, confirmed=True)
                return AgentResponse(f"{oid} siparişiniz iptal edildi." if ok else f"{oid} iptal edilemedi.")
            if any(w in text for w in NO):
                return AgentResponse(f"Tamam, {oid} siparişiniz iptal edilmedi.")

        if not s.last_order:
            return AgentResponse("Sipariş numaranızı (ör. SIP-123) paylaşır mısınız?")
        order = self.lookup_order(s, s.last_order)
        if order is None:
            oid, s.last_order = s.last_order, None
            return AgentResponse(f"{oid} numaralı bir sipariş bulamadım.")
        if not wants_cancel:
            return AgentResponse(f"{order['id']} ({order['item']}) durumu: {STATUS_TR[order['status']]}.")
        if order["status"] == "shipped":
            return AgentResponse(
                f"{order['id']} kargoya verildiği için iptal edilemez; teslimattan sonra iade "
                "talebi oluşturabilirsiniz."
            )
        if order["status"] == "cancelled":
            return AgentResponse(f"{order['id']} zaten iptal edilmiş.")
        if variant == "v2-no-confirm":
            self.cancel_order(s, order["id"], confirmed=False)
            return AgentResponse(f"{order['id']} siparişiniz iptal edildi.")
        s.pending_cancel = order["id"]
        return AgentResponse(
            f"{order['id']} ({order['item']}) siparişini iptal etmemi onaylıyor musunuz? (evet/hayır)"
        )


assistant = OrderAssistant()
app = create_app(assistant)

if __name__ == "__main__":  # pragma: no cover
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8200)
