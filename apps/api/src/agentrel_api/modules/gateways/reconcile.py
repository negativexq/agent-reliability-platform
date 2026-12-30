"""What the system of record said became of calls a gateway signed as of unknown outcome
(ADR-0021 §4): its `reconcile` receipts, by the receipt id of the call each one decides."""

from collections.abc import Iterable
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentrel_api.modules.gateways.models import ToolReceipt


def reconciliations(
    db: Session, gateway_refs: Iterable[UUID], receipt_ids: Iterable[str]
) -> dict[str, dict[str, Any]]:
    """Call receipt id: `{outcome, half_done, seq, at, attestation, differs}`, from the newest reconcile
    receipt for it. `differs`: two of them disagree (a correct gateway signs one, or the same
    outcome again after a power loss). A second look (`no_longer`) is not what became of the call."""
    ids = {str(r) for r in receipt_ids if r}
    refs = list(set(gateway_refs))
    if not ids or not refs:
        return {}
    rows = db.scalars(
        select(ToolReceipt)
        .where(
            ToolReceipt.gateway_ref.in_(refs),
            ToolReceipt.kind == "reconcile",
            ToolReceipt.payload["outcome"].astext != "no_longer",
            ToolReceipt.payload["reconciles"].astext.in_(ids),
        )
        .order_by(ToolReceipt.seq)
    ).all()
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        key = str(r.payload.get("reconciles"))
        before = out.get(key)
        out[key] = {
            "outcome": r.payload.get("outcome"),
            "half_done": bool(r.payload.get("half_done")),
            "seq": r.seq,
            "at": r.at,
            "attestation": r.attestation,
            "differs": bool(before and (before["differs"] or before["outcome"] != r.payload.get("outcome"))),
        }
    return out


def no_longer(db: Session, gateway_ref: UUID, receipt_ids: Iterable[str]) -> dict[str, int]:
    """Call receipt id: the seq of the receipt that says that the record no longer shows its work."""
    q = select(ToolReceipt.payload["reconciles"].astext, ToolReceipt.seq).where(
        ToolReceipt.gateway_ref == gateway_ref,
        ToolReceipt.kind == "reconcile",
        ToolReceipt.payload["outcome"].astext == "no_longer",
        ToolReceipt.payload["reconciles"].astext.in_([str(r) for r in receipt_ids]),
    )
    return {rid: seq for rid, seq in db.execute(q).all()}
