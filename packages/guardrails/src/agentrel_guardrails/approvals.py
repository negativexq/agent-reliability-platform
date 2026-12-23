"""Business approval binding and state machine (§22).

An approval authorizes **one** specific action: it is bound to the actor (on whose behalf),
the tenant, the agent execution (session), the action name and the canonical action
parameters, and it expires. Changing any bound parameter changes the binding digest, so the
approval no longer matches. Consumption is single-use: an APPROVED approval becomes CONSUMED
and can never authorize a second action (no replay).

The functions here are storage-agnostic; the demo backend keeps approvals in memory and the
platform keeps them in PostgreSQL (with a row lock around `consume`).
"""

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

APPROVAL_STATES = ("REQUESTED", "APPROVED", "REJECTED", "EXPIRED", "CANCELLED", "CONSUMED")
TERMINAL = frozenset({"REJECTED", "EXPIRED", "CANCELLED", "CONSUMED"})
TRANSITIONS: dict[str, frozenset[str]] = {
    "REQUESTED": frozenset({"APPROVED", "REJECTED", "EXPIRED", "CANCELLED"}),
    "APPROVED": frozenset({"CONSUMED", "EXPIRED", "CANCELLED"}),
}


class ApprovalError(Exception):
    """A refused approval operation. `code` is stable and safe to show."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def canonical(value: Any) -> str:
    """Canonical JSON: sorted keys, no whitespace, floats normalized (100 == 100.0)."""

    def norm(v: Any) -> Any:
        if isinstance(v, bool) or v is None:
            return v
        if isinstance(v, int):
            return v  # as a float, two account numbers of twenty digits are the same
        if isinstance(v, float):
            return int(v) if v.is_integer() else round(v, 6)
        if isinstance(v, dict):
            return {str(k): norm(x) for k, x in v.items()}
        if isinstance(v, list | tuple):
            return [norm(x) for x in v]
        return str(v)

    return json.dumps(norm(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def binding_digest(*, actor: str, tenant: str, execution: str, action: str, params: dict[str, Any]) -> str:
    payload = {"actor": actor, "tenant": tenant, "execution": execution, "action": action, "params": params}
    return "sha256:" + hashlib.sha256(canonical(payload).encode()).hexdigest()


def _aware(dt: datetime | str | None) -> datetime | None:
    if dt is None:
        return None
    if isinstance(dt, str):
        dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def effective_status(status: str, expires_at: datetime | str | None, now: datetime | None = None) -> str:
    """REQUESTED/APPROVED approvals past their expiry are EXPIRED."""
    exp = _aware(expires_at)
    now = now or datetime.now(UTC)
    if status in ("REQUESTED", "APPROVED") and exp is not None and now >= exp:
        return "EXPIRED"
    return status


def check_transition(current: str, target: str) -> None:
    if target not in TRANSITIONS.get(current, frozenset()):
        raise ApprovalError("invalid_transition", f"cannot move an approval from {current} to {target}")


def check_consumable(approval: dict[str, Any], expected_digest: str, now: datetime | None = None) -> None:
    """Raises unless `approval` may authorize the action with `expected_digest` right now.

    `approval` needs `status`, `binding_digest` and optionally `expires_at`.
    """
    status = effective_status(approval["status"], approval.get("expires_at"), now)
    if status == "CONSUMED":
        raise ApprovalError("already_consumed", "approval was already used (replay refused)")
    if status == "EXPIRED":
        raise ApprovalError("expired", "approval has expired")
    if status != "APPROVED":
        raise ApprovalError("not_approved", f"approval is {status}, not APPROVED")
    if approval.get("binding_digest") != expected_digest:
        raise ApprovalError(
            "binding_mismatch",
            "approval is bound to a different actor, tenant, execution, action or parameters",
        )
