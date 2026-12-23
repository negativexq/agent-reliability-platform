"""Watching a tool gateway's receipt chain (ADR-0021 §4, stage 4).

What the chain shows becomes findings of the gateway, handled like a monitor's (incidents,
alerts, a person resolves them):

- `chain_event`: a second receipt for a sequence number, a broken link, or a checkpoint that
  disagrees with a stored receipt or goes back in the chain. A correct gateway never sends
  one, so it is critical and opens at once (ingest queues a sweep).
- `receipt_gap`: receipts missing from the chain once the gap is older than
  `receipt_gap_grace_s`, since batches can arrive out of order.
- `checkpoint_missing`: a gateway that has sent checkpoints and sends none for
  `checkpoint_max_age_s`. A gateway that never sent one has not started; nothing is missed.
- `outcome_unknown`: calls the gateway signed as of unknown outcome (no answer after sending:
  a timeout, or a stop) that no reconcile receipt has decided `unknown_outcome_grace_s` after
  they arrived: whether they took effect has to be checked by hand in the system of record.
- `tool_changed`: an MCP server describes a tool otherwise than a person has read it (ADR-0039). The
  gateway says so in its checkpoints, and refuses the tool.
- `sessions_not_shared`: two copies of one gateway are running and do not name the same shared folder
  (ADR-0041), so each counts a session for itself and a limit holds once per copy.

When the condition clears (the receipts arrive, checkpoints resume) the finding records
`cleared_at` and stays for a person to resolve. The periodic sweep runs every few minutes.
"""

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import String, cast, exists, func, or_, select, text
from sqlalchemy.orm import Session, aliased

from agentrel_api.core.config import get_settings
from agentrel_api.core.db import session_scope, utcnow
from agentrel_api.modules.gateways.models import (
    CHAIN_EVENTS,
    ChainEvent,
    Gateway,
    GatewayCheckpoint,
    ToolReceipt,
)
from agentrel_api.modules.monitoring.models import Finding
from agentrel_api.workers import queue
from agentrel_api.workers.queue import ClaimedJob

JOB_KIND = "gateway.sweep"
MAX_GAPS = 50
EVENT_TITLES = {
    "conflict": "Two different receipts for one sequence number",
    "link_mismatch": "A receipt does not link to the one before it",
    "checkpoint_mismatch": "A checkpoint disagrees with the stored chain",
}


def gaps(db: Session, g: Gateway) -> list[dict[str, int]]:
    """Missing sequence numbers up to the highest one known (received, or named by a checkpoint)."""
    top = max(g.max_seq, g.checkpoint_seq or 0)
    if top <= g.verified_seq:
        return []
    rows = db.execute(
        text(
            """
            WITH s AS (
                SELECT seq FROM tool_receipts WHERE gateway_ref = :g AND seq > :v
                UNION ALL SELECT :v UNION ALL SELECT :top + 1
            ), w AS (SELECT seq, lead(seq) OVER (ORDER BY seq) AS nxt FROM s)
            SELECT seq + 1 AS from_seq, nxt - 1 AS to_seq FROM w
            WHERE nxt > seq + 1 ORDER BY seq LIMIT :n
            """
        ),
        {"g": g.id, "v": g.verified_seq, "top": top, "n": MAX_GAPS},
    ).all()
    return [{"from_seq": a, "to_seq": b} for a, b in rows]


def _live(db: Session, g: Gateway) -> list[Finding]:
    return list(db.scalars(select(Finding).where(Finding.gateway_id == g.id, Finding.status != "resolved")))


def health(db: Session, g: Gateway, live: list[Finding] | None = None) -> dict[str, Any]:
    """`broken` (a chain event not resolved), `silent` (checkpoints stopped), `gaps` (receipts
    missing now) or `ok`, and how many of its findings are not resolved."""
    live = _live(db, g) if live is None else live
    uncleared = {f.kind for f in live if not (f.evidence or {}).get("cleared_at")}
    if "chain_event" in uncleared:
        status = "broken"
    elif "checkpoint_missing" in uncleared:
        status = "silent"
    elif gaps(db, g):
        status = "gaps"
    else:
        status = "ok"
    return {"status": status, "live_findings": len(live)}


def _open(
    db: Session, g: Gateway, kind: str, key: str, title: str, severity: str, ev: dict[str, Any], n: int
):
    from agentrel_api.modules.monitoring.service import open_finding

    open_finding(db, g, kind, key, f"{title} (gateway {g.name})", severity, ev, [], occurrences=n)


def _clear(db: Session, g: Gateway, kind: str, key: str, now: datetime) -> None:
    from agentrel_api.modules.monitoring.service import live_finding

    f = live_finding(db, g, kind, key)
    if f is not None and not (f.evidence or {}).get("cleared_at"):
        f.evidence = {**(f.evidence or {}), "cleared_at": now.isoformat()}
        f.updated_at = now


def _events(db: Session, g: Gateway) -> None:
    from agentrel_api.modules.monitoring.service import live_finding

    for kind in CHAIN_EVENTS:
        total = db.scalar(
            select(func.count())
            .select_from(ChainEvent)
            .where(ChainEvent.gateway_ref == g.id, ChainEvent.kind == kind)
        )
        if not total:
            continue
        newest = db.scalar(
            select(Finding)
            .where(Finding.gateway_id == g.id, Finding.kind == "chain_event", Finding.key == kind)
            .order_by(Finding.first_seen_at.desc())
            .limit(1)
        )
        new = total - int((newest.evidence or {}).get("events_total", 0) if newest else 0)
        if new <= 0:
            continue  # each event is counted once, also after its finding was resolved
        last = db.scalar(
            select(ChainEvent)
            .where(ChainEvent.gateway_ref == g.id, ChainEvent.kind == kind)
            .order_by(ChainEvent.created_at.desc(), ChainEvent.id.desc())
            .limit(1)
        )
        assert last is not None
        live = live_finding(db, g, "chain_event", kind)
        _open(
            db,
            g,
            "chain_event",
            kind,
            EVENT_TITLES[kind],
            "critical",
            {
                "event": kind,
                "events_total": total,
                "last": {"seq": last.seq, "detail": last.detail, "at": last.created_at.isoformat()},
            },
            (live.occurrences if live else 0) + new,
        )


def _gaps(db: Session, g: Gateway, now: datetime) -> None:
    found = gaps(db, g)
    if not found:
        _clear(db, g, "receipt_gap", "gaps", now)
        return
    first = found[0]
    # when the platform could first tell: a later receipt, or a checkpoint naming the missing seq
    since = min(
        (
            t
            for t in (
                db.scalar(
                    select(func.min(ToolReceipt.received_at)).where(
                        ToolReceipt.gateway_ref == g.id, ToolReceipt.seq > first["to_seq"]
                    )
                ),
                db.scalar(
                    select(func.min(GatewayCheckpoint.received_at)).where(
                        GatewayCheckpoint.gateway_ref == g.id, GatewayCheckpoint.seq >= first["from_seq"]
                    )
                ),
            )
            if t is not None
        ),
        default=now,
    )
    if (now - since).total_seconds() < get_settings().receipt_gap_grace_s:
        return
    missing = sum(x["to_seq"] - x["from_seq"] + 1 for x in found)
    _open(
        db,
        g,
        "receipt_gap",
        "gaps",
        f"{missing} receipt(s) never arrived",
        "high",
        {"gaps": found, "missing": missing, "since": since.isoformat(), "verified_seq": g.verified_seq},
        missing,
    )


def _checkpoints(db: Session, g: Gateway, now: datetime) -> None:
    if g.checkpoint_received_at is None:
        return  # never sent one: not started, nothing to miss
    silent = (now - g.checkpoint_received_at).total_seconds()
    if silent <= get_settings().checkpoint_max_age_s:
        _clear(db, g, "checkpoint_missing", "checkpoint", now)
        return
    _open(
        db,
        g,
        "checkpoint_missing",
        "checkpoint",
        "Checkpoints stopped arriving",
        "high",
        {
            "last_checkpoint_received_at": g.checkpoint_received_at.isoformat(),
            "last_checkpoint_seq": g.checkpoint_seq,
            "last_received_at": g.last_received_at.isoformat() if g.last_received_at else None,
            "silent_s": int(silent),
        },
        1,
    )


def unreconciled(db: Session, g: Gateway) -> list[Any]:
    """Call receipts of unknown outcome that no reconcile receipt decides, oldest first. A call
    is decided once a reconcile receipt for it is on the verified chain (a gap before one could
    hide another) and none of its reconcile receipts disagree."""
    rec = aliased(ToolReceipt)
    calls = db.execute(
        select(ToolReceipt.seq, ToolReceipt.tool, ToolReceipt.receipt_id, ToolReceipt.received_at)
        .where(
            ToolReceipt.gateway_ref == g.id,
            ToolReceipt.kind == "call",
            ToolReceipt.payload["upstream"]["unknown"].astext == "true",
            ~exists().where(
                rec.gateway_ref == g.id,
                rec.kind == "reconcile",
                rec.payload["reconciles"].astext == cast(ToolReceipt.receipt_id, String),
                rec.seq <= g.verified_seq,
            ),
        )
        .order_by(ToolReceipt.seq)
    ).all()
    disputed = {
        rid
        for (rid,) in db.execute(
            select(rec.payload["reconciles"].astext)
            .where(rec.gateway_ref == g.id, rec.kind == "reconcile")
            .group_by(text("1"))  # the same expression twice would bind its key twice
            .having(func.count(func.distinct(rec.payload["outcome"].astext)) > 1)
        ).all()
    }
    if not disputed:
        return list(calls)
    # a call decided both ways stays open: a person has to look at the system of record
    listed = {r.receipt_id for r in calls}
    more = db.execute(
        select(ToolReceipt.seq, ToolReceipt.tool, ToolReceipt.receipt_id, ToolReceipt.received_at).where(
            ToolReceipt.gateway_ref == g.id,
            ToolReceipt.kind == "call",
            cast(ToolReceipt.receipt_id, String).in_(disputed),
        )
    ).all()
    return sorted([*calls, *(r for r in more if r.receipt_id not in listed)], key=lambda r: r.seq)


def _unknown(db: Session, g: Gateway, now: datetime) -> None:
    grace = get_settings().unknown_outcome_grace_s
    old = [r for r in unreconciled(db, g) if (now - r.received_at).total_seconds() >= grace]
    if not old:
        _clear(db, g, "outcome_unknown", "unknown", now)
        return
    _open(
        db,
        g,
        "outcome_unknown",
        "unknown",
        f"{len(old)} call(s) of unknown outcome not reconciled",
        "high",
        {
            "calls": [
                {
                    "seq": r.seq,
                    "tool": r.tool,
                    "receipt_id": str(r.receipt_id),
                    "received_at": r.received_at.isoformat(),
                }
                for r in old[:20]
            ],
            "unresolved": len(old),
            "grace_s": grace,
        },
        len(old),
    )


def _tools(db: Session, g: Gateway, now: datetime) -> None:
    if not g.tools_changed:
        _clear(db, g, "tool_changed", "tools", now)
        return
    names = ", ".join(sorted(g.tools_changed))
    _open(
        db,
        g,
        "tool_changed",
        "tools",
        f"{names[:200]}: the server no longer describes it as pinned",
        "high",
        {"tools": g.tools_changed},
        len(g.tools_changed),
    )


def copies(db: Session, g: Gateway) -> list[Gateway]:
    """The gateway, the one it is a copy of and the other copies, in the order they were registered."""
    main = g.copy_of or g.id
    q = select(Gateway).where(or_(Gateway.id == main, Gateway.copy_of == main))
    return list(db.scalars(q.order_by(Gateway.created_at, Gateway.id)))


def _sessions(db: Session, g: Gateway, now: datetime) -> None:
    """Compares a running gateway with the first running one of its group; the later one gets the finding,
    so two copies that do not share make one."""
    alive = timedelta(seconds=get_settings().checkpoint_max_age_s)
    running = [
        c for c in copies(db, g) if c.checkpoint_received_at and now - c.checkpoint_received_at <= alive
    ]
    first = running[0] if running else g
    # a gateway that names no folder shares with nobody, or is from before it could say so
    if first.id == g.id or g not in running or (g.sessions_in and g.sessions_in == first.sessions_in):
        _clear(db, g, "sessions_not_shared", "sessions", now)
        return
    _open(
        db,
        g,
        "sessions_not_shared",
        "sessions",
        f"{g.name} and {first.name} do not share their sessions",
        "high",
        {
            "with": {"id": str(first.id), "name": first.name},
            "folders": {first.name: first.sessions_in, g.name: g.sessions_in},
        },
        1,
    )


def sweep(now: datetime | None = None, gateway_id: UUID | None = None) -> int:
    """Checks every gateway (or one); returns how many were checked. One transaction per
    gateway, under its row lock, so a sweep and an ingest batch do not interleave."""
    now = now or utcnow()
    with session_scope() as db:
        q = select(Gateway.id)
        if gateway_id is not None:
            q = q.where(Gateway.id == gateway_id)
        ids = list(db.scalars(q))
    for gid in ids:
        with session_scope() as db:
            g = db.scalar(select(Gateway).where(Gateway.id == gid).with_for_update())
            if g is None:
                continue
            _events(db, g)
            _gaps(db, g, now)
            _checkpoints(db, g, now)
            _unknown(db, g, now)
            _tools(db, g, now)
            _sessions(db, g, now)
    return len(ids)


def handle_sweep(job: ClaimedJob) -> None:
    gid = job.payload.get("gateway_id")
    sweep(gateway_id=UUID(gid) if gid else None)


def queue_after_ingest(
    db: Session, g: Gateway, events: int, found: list[dict[str, int]], unknown: int = 0
) -> None:
    """Called by ingest: a new chain event is looked at now, a gap once its grace has passed, a
    call of unknown outcome once its reconciliation is overdue; a reconcile receipt clears it
    at the next sweep."""
    if events:
        queue.enqueue(
            db,
            JOB_KIND,
            {"gateway_id": str(g.id)},
            workspace_id=g.workspace_id,
            dedupe_key=f"{JOB_KIND}:{g.id}:e{events}",
            priority=50,
        )
    if found:
        first = found[0]
        queue.enqueue(
            db,
            JOB_KIND,
            {"gateway_id": str(g.id)},
            workspace_id=g.workspace_id,
            dedupe_key=f"{JOB_KIND}:{g.id}:g{first['from_seq']}-{first['to_seq']}",
            delay_s=get_settings().receipt_gap_grace_s + 1,
            priority=50,
        )
    if unknown:
        queue.enqueue(
            db,
            JOB_KIND,
            {"gateway_id": str(g.id)},
            workspace_id=g.workspace_id,
            dedupe_key=f"{JOB_KIND}:{g.id}:u{g.max_seq}",
            delay_s=get_settings().unknown_outcome_grace_s + 1,
            priority=50,
        )


def queue_checkpoint_news(db: Session, g: Gateway) -> None:
    """A checkpoint, of this gateway or of a copy, named other changed tools or another shared folder than
    the one before it."""
    queue.enqueue(
        db,
        JOB_KIND,
        {"gateway_id": str(g.id)},
        workspace_id=g.workspace_id,
        dedupe_key=f"{JOB_KIND}:{g.id}:t{utcnow().isoformat()}",
        priority=50,
    )


def schedule(db: Session, at: datetime) -> None:
    """The periodic sweep, once per five minutes however many workers ask."""
    bucket = at - timedelta(minutes=at.minute % 5, seconds=at.second, microseconds=at.microsecond)
    queue.enqueue(db, JOB_KIND, {}, dedupe_key=f"{JOB_KIND}:{bucket:%Y-%m-%dT%H:%M}")
