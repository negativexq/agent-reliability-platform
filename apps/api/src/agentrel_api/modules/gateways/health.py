"""Watching a tool gateway's receipt chain (ADR-0021 §4, stage 4).

What the chain shows becomes findings of the gateway, handled like a monitor's (incidents,
alerts, a person resolves them):

- `chain_event`: a second receipt for a sequence number, a broken link, or a checkpoint that
  disagrees with a stored receipt or goes back in the chain. A correct gateway never sends
  one, so it is critical and opens at once (ingest queues a sweep).
- `receipt_gap`: receipts missing from the chain once the gap is older than
  `receipt_gap_grace_s`, since batches can arrive out of order.
- `checkpoint_missing`: a gateway that has sent checkpoints and sends none for
  `checkpoint_max_age_s`. Also one that has never sent any, `gateway_start_grace_s` after it was
  registered: the agent's calls may be going around it. Revoking its keys says that it will not run.
- `outcome_unknown`: calls the gateway signed as of unknown outcome (no answer after sending:
  a timeout, or a stop) that no reconcile receipt has decided `unknown_outcome_grace_s` after
  they arrived: whether they took effect has to be checked by hand in the system of record. The same
  for calls that the tool only accepted (202), after `accepted_call_grace_s`.
- `tool_changed`: an MCP server describes a tool otherwise than a person has read it (ADR-0039). The
  gateway says so in its checkpoints, and refuses the tool.
- `sessions_not_shared`: two copies of one gateway are running and do not name the same shared folder
  (ADR-0041), so each counts a session for itself and a limit holds once per copy. Two gateways of one
  agent that were registered apart may each have a job of their own, so there it takes a session whose
  calls went through both, or a total of the same name in the policy of both.
- `bypass_possible`: the last try found a way around the gateway (ADR-0045): the agent can connect to a
  tool's upstream, which takes calls without the gateway's token, or to an address it must not reach.
- `total_reached`: calls were refused, or left to a person, because a total of the policy is used up
  (ADR-0059): more is done than somebody thought there would be, or the limit is too low.
- `no_longer_done`: a call had been done, and when the gateway read the system of record again the work was
  not there any more (ADR-0064): another system wrote the old value back, a call that was given up arrived
  late, or somebody changed it on purpose, which only a person can tell. Each is counted once.
- `half_done`: a tool made a change, as its own record shows (ADR-0067) or as it said, and the record that
  decides says that the work is not done (ADR-0066). The two do not agree, and only a person can put that
  right. Counted in the same way.

When the condition clears (the receipts arrive, checkpoints resume) the finding records
`cleared_at` and stays for a person to resolve. The periodic sweep runs every few minutes.
"""

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agentrel_guardrails.receipts import BoundaryResult, WorkNotShown
from sqlalchemy import String, cast, exists, func, or_, select, text
from sqlalchemy.orm import Session, aliased

from agentrel_api.core.config import get_settings
from agentrel_api.core.db import session_scope, utcnow
from agentrel_api.modules.gateways.models import (
    CHAIN_EVENTS,
    ChainEvent,
    Gateway,
    GatewayCheckpoint,
    GatewayKey,
    ToolReceipt,
)
from agentrel_api.modules.monitoring.models import Finding
from agentrel_api.workers import queue
from agentrel_api.workers.queue import ClaimedJob

JOB_KIND = "gateway.sweep"
MAX_GAPS = 50
# how far back a session that two gateways took calls of is looked for
SPLIT_WINDOW = timedelta(days=1)
SPLIT_RECEIPTS = 5_000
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


def work_shown(db: Session, workspace_id: UUID, name: str | None) -> dict[str, Any]:
    """What the gateway a version declares, and its copies, last said about tools without a proof of done
    work (ADR-0065). `silent`: those that run and do not say it. A copy that never started has answered no
    agent. Without times: a review stands for this, and it must not change with every checkpoint."""
    named = select(Gateway).where(Gateway.workspace_id == workspace_id, Gateway.name == name)
    main = db.scalar(named) if name else None
    group: list[Gateway] = []
    if main is not None:
        of_it = or_(Gateway.id == main.id, Gateway.copy_of == main.id)
        group = list(db.scalars(select(Gateway).where(of_it)))
    running = sorted((g for g in group if g.checkpoint_at is not None), key=lambda g: g.name)
    said = [g for g in running if g.work_not_shown is not None]
    every = [WorkNotShown(**(g.work_not_shown or {})) for g in said]
    return {
        "gateway": name,
        "said_by": [g.name for g in said],
        "silent": [g.name for g in running if g.work_not_shown is None],
        "tools": sorted({t for w in every for t in w.tools}),
        "not_labelled": sorted({t for w in every for t in w.not_labelled}),
    }


def _live(db: Session, g: Gateway) -> list[Finding]:
    return list(db.scalars(select(Finding).where(Finding.gateway_id == g.id, Finding.status != "resolved")))


def health(db: Session, g: Gateway, live: list[Finding] | None = None) -> dict[str, Any]:
    """`broken` (a chain event not resolved), `not_started` (nothing has ever arrived), `silent`
    (checkpoints stopped), `gaps` (receipts missing now) or `ok`, and how many of its findings are
    not resolved."""
    live = _live(db, g) if live is None else live
    uncleared = {f.kind for f in live if not (f.evidence or {}).get("cleared_at")}
    if "chain_event" in uncleared:
        status = "broken"
    elif g.checkpoint_received_at is None and g.last_received_at is None:
        status = "not_started"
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
        _never_started(db, g, now)
        return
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


def _never_started(db: Session, g: Gateway, now: datetime) -> None:
    waited = (now - g.created_at).total_seconds()
    if waited < get_settings().gateway_start_grace_s:
        return
    in_use = select(GatewayKey.id).where(GatewayKey.gateway_ref == g.id, GatewayKey.revoked_at.is_(None))
    if db.scalar(in_use.limit(1)) is None:  # a person took its keys away: it is not meant to run
        _clear(db, g, "checkpoint_missing", "checkpoint", now)
        return
    _open(
        db,
        g,
        "checkpoint_missing",
        "checkpoint",
        "Registered, and no checkpoint has ever arrived",
        "high",
        {
            "last_checkpoint_received_at": None,
            "registered_at": g.created_at.isoformat(),
            "last_received_at": g.last_received_at.isoformat() if g.last_received_at else None,
            "silent_s": int(waited),
        },
        1,
    )


def unreconciled(db: Session, g: Gateway) -> list[Any]:
    """Call receipts of unknown outcome that no reconcile receipt decides, oldest first. A call
    is decided once a reconcile receipt for it is on the verified chain (a gap before one could
    hide another) and none of its reconcile receipts disagree."""
    rec = aliased(ToolReceipt)
    what = (
        ToolReceipt.seq,
        ToolReceipt.tool,
        ToolReceipt.receipt_id,
        ToolReceipt.received_at,
        ToolReceipt.payload["upstream"]["status"].astext.label("status"),  # there: it was accepted
    )
    calls = db.execute(
        select(*what)
        .where(
            ToolReceipt.gateway_ref == g.id,
            ToolReceipt.kind == "call",
            ToolReceipt.payload["upstream"]["unknown"].astext == "true",
            ~exists().where(
                rec.gateway_ref == g.id,
                rec.kind == "reconcile",
                rec.payload["outcome"].astext != "no_longer",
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
            .where(
                rec.gateway_ref == g.id,
                rec.kind == "reconcile",
                rec.payload["outcome"].astext != "no_longer",
            )
            .group_by(text("1"))  # the same expression twice would bind its key twice
            .having(func.count(func.distinct(rec.payload["outcome"].astext)) > 1)
        ).all()
    }
    if not disputed:
        return list(calls)
    # a call decided both ways stays open: a person has to look at the system of record
    listed = {r.receipt_id for r in calls}
    more = db.execute(
        select(*what).where(
            ToolReceipt.gateway_ref == g.id,
            ToolReceipt.kind == "call",
            cast(ToolReceipt.receipt_id, String).in_(disputed),
        )
    ).all()
    return sorted([*calls, *(r for r in more if r.receipt_id not in listed)], key=lambda r: r.seq)


def _unknown(db: Session, g: Gateway, now: datetime) -> None:
    s = get_settings()
    grace = {False: s.unknown_outcome_grace_s, True: s.accepted_call_grace_s}  # by whether it was accepted
    old = [
        r for r in unreconciled(db, g) if (now - r.received_at).total_seconds() >= grace[r.status is not None]
    ]
    if not old:
        _clear(db, g, "outcome_unknown", "unknown", now)
        return
    _open(
        db,
        g,
        "outcome_unknown",
        "unknown",
        f"{len(old)} call(s) of unknown outcome not reconciled",  # accepted ones too: nobody knows it either
        "high",
        {
            "calls": [
                {
                    "seq": r.seq,
                    "tool": r.tool,
                    "receipt_id": str(r.receipt_id),
                    "received_at": r.received_at.isoformat(),
                    **({"accepted": True} if r.status is not None else {}),
                }
                for r in old[:20]
            ],
            "unresolved": len(old),
            "grace_s": grace[False],
            "accepted_grace_s": grace[True],
        },
        len(old),
    )


def _for_a_person(db: Session, g: Gateway, kind: str, which: Any, what_it_is: str) -> None:
    """What the reconcile receipts say that only a person can put right: one finding for each tool. What a
    person has resolved is not brought up again."""
    before: dict[str, Finding] = {}  # by the tool, the newest one
    q = select(Finding).where(Finding.gateway_id == g.id, Finding.kind == kind)
    for f in db.scalars(q.order_by(Finding.first_seen_at)):
        before[f.key] = f
    # up to where they were counted: when they came in, as one behind a gap has a lower seq than others
    counted = max((str((f.evidence or {}).get("counted_to", "")) for f in before.values()), default="")
    what = (
        ToolReceipt.received_at,
        ToolReceipt.seq,
        ToolReceipt.tool,
        ToolReceipt.trace_id,
        ToolReceipt.at,
        ToolReceipt.payload["reconciles"].astext.label("call"),
    )
    new: dict[str, list[dict[str, Any]]] = {}
    upto = counted
    for r in db.execute(
        select(*what)
        .where(
            ToolReceipt.gateway_ref == g.id,
            ToolReceipt.kind == "reconcile",
            which,
            *([ToolReceipt.received_at > datetime.fromisoformat(counted)] if counted else []),
        )
        .order_by(ToolReceipt.received_at, ToolReceipt.seq)
    ):
        upto = r.received_at.isoformat()
        seen = {"seq": r.seq, "receipt_id": r.call, "trace_id": r.trace_id, "at": r.at.isoformat()}
        new.setdefault(str(r.tool), []).append(seen)
    for tool, calls in new.items():
        live = before.get(tool)
        had = live if live is not None and live.status != "resolved" else None
        n = (had.occurrences if had else 0) + len(calls)
        _open(
            db,
            g,
            kind,
            tool,
            f"{tool}: {n} call(s) {what_it_is}",
            "high",
            {
                "calls": [*((had.evidence or {}).get("calls", []) if had else []), *calls][-20:],
                "counted_to": upto,
            },
            n,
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


def _boundary(db: Session, g: Gateway, now: datetime) -> None:
    ways = BoundaryResult(**g.boundary).ways if g.boundary else {}
    around = [*ways.get("tools", ()), *ways.get("addresses", ())]
    if not around:
        _clear(db, g, "bypass_possible", "boundary", now)
        return
    assert g.boundary is not None
    _open(
        db,
        g,
        "bypass_possible",
        "boundary",
        f"The agent can go around the gateway: {', '.join(around)[:200]}",
        "high",
        {**ways, "tried_at": g.boundary["at"]},
        len(around),
    )


def _totals(db: Session, g: Gateway, now: datetime) -> None:
    reached = {t["name"]: t for t in g.totals if t["stopped"]}
    for f in _live(db, g):
        if f.kind == "total_reached" and f.key not in reached:
            _clear(db, g, "total_reached", f.key, now)
    for name, t in reached.items():
        title = f"{name}: {t['stopped']} call(s) not made, at most {t['max']} within the last {t['per']}"
        _open(db, g, "total_reached", name, title, "high", {"total": t}, t["stopped"])


def _recent_sessions(g: Gateway, now: datetime) -> Any:
    """The sessions whose calls the gateway took lately, from its newest receipts."""
    session = ToolReceipt.payload["context"]["session_id"].astext
    return select(session.label("session")).where(
        ToolReceipt.gateway_ref == g.id,
        ToolReceipt.seq > g.max_seq - SPLIT_RECEIPTS,
        ToolReceipt.received_at > now - SPLIT_WINDOW,
        ToolReceipt.kind == "call",
        session.is_not(None),
    )


def _split(db: Session, g: Gateway, running: list[Gateway], now: datetime) -> dict[str, Any] | None:
    """A running gateway of the same agent, registered before `g` and not as its copy, that does not share
    a folder with it, and has a total of the same name or took calls of the same sessions."""
    own = {t["name"] for t in g.totals}
    for other in running:
        if other.id == g.id:
            return None
        if (other.copy_of or other.id) == (g.copy_of or g.id) or _shares(g, other):
            continue
        if twice := sorted(own & {t["name"] for t in other.totals}):
            return {"other": other, "totals": twice}
        both = _recent_sessions(g, now).intersect(_recent_sessions(other, now)).subquery()
        n, example = db.execute(select(func.count(), func.min(both.c.session))).one()
        if n:
            return {"other": other, "sessions": {"both": n, "example": example[:200]}}
    return None


def _shares(a: Gateway, b: Gateway) -> bool:
    # a gateway that names no folder shares with nobody, or is from before it could say so
    return a.sessions_in is not None and a.sessions_in == b.sessions_in


def _sessions(db: Session, g: Gateway, now: datetime) -> None:
    """Compares a running gateway with those of its agent registered before it: the first running copy of
    the same one, then the ones registered apart. The later one gets the finding, so two make one."""
    alive = now - timedelta(seconds=get_settings().checkpoint_max_age_s)
    q = select(Gateway).where(Gateway.agent_id == g.agent_id, Gateway.checkpoint_received_at >= alive)
    running = list(db.scalars(q.order_by(Gateway.created_at, Gateway.id)))
    found = None
    if g in running:
        first = next(c for c in running if (c.copy_of or c.id) == (g.copy_of or g.id))
        if first.id != g.id and not _shares(g, first):
            found = {"other": first}
        else:
            found = _split(db, g, running, now)
    if found is None:
        _clear(db, g, "sessions_not_shared", "sessions", now)
        return
    other = found.pop("other")
    _open(
        db,
        g,
        "sessions_not_shared",
        "sessions",
        f"{g.name} and {other.name} do not share their sessions",
        "high",
        {
            "with": {"id": str(other.id), "name": other.name},
            "folders": {other.name: other.sessions_in, g.name: g.sessions_in},
            **found,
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
            said = ToolReceipt.payload
            gone = "were done, and the record no longer shows it"
            _for_a_person(db, g, "no_longer_done", said["outcome"].astext == "no_longer", gone)
            _for_a_person(db, g, "half_done", said["half_done"].astext == "true", "are half done")
            _tools(db, g, now)
            _boundary(db, g, now)
            _totals(db, g, now)
            _sessions(db, g, now)
    return len(ids)


def handle_sweep(job: ClaimedJob) -> None:
    gid = job.payload.get("gateway_id")
    sweep(gateway_id=UUID(gid) if gid else None)


def queue_after_ingest(
    db: Session, g: Gateway, events: int, found: list[dict[str, int]], unknown: int = 0, undone: bool = False
) -> None:
    """Called by ingest: a new chain event is looked at now, a gap once its grace has passed, a
    call of unknown outcome once its reconciliation is overdue; a reconcile receipt clears it
    at the next sweep."""
    if undone:
        queue.enqueue(
            db,
            JOB_KIND,
            {"gateway_id": str(g.id)},
            workspace_id=g.workspace_id,
            dedupe_key=f"{JOB_KIND}:{g.id}:n{utcnow().isoformat()}",  # one behind a gap adds no higher seq
            priority=50,
        )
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
    """A checkpoint, of this gateway or of a copy, named other changed tools, another shared folder or
    another way around the gateway than the one before it."""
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
