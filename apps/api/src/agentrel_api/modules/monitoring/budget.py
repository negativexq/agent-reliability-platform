"""An error budget for a monitor (ADR-0053).

`max_failure_rate` says which share of the checked traces may fail. Over 30 days that is a budget: with 5%
and 1,000 traces, 50. A finding opens when it is used up too fast, by the windows of Google's SRE workbook
(https://sre.google/workbook/alerting-on-slos/):

- `fast`: 14.4 times the allowed rate over an hour, or 6 times over six hours. The month's budget would last
  two days, or five.
- `slow`: more than allowed over three days, or over all 30.

Agents have few traces, and one failure out of three says little. So the rate must be too high in a short
window as well (a problem that is over opens nothing), the lower end of its 95% interval must be over the
limit, and at least `NEED` traces must have failed: the rules are asked after every trace, and asked often
enough, chance answers.

A comparison with an earlier rate (`service.detect_regression`) finds what became worse. This finds what was
never good enough.
"""

from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any, NamedTuple

from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.orm import Session

from agentrel_api.core.db import utcnow
from agentrel_api.modules.evaluations.stats import wilson_interval
from agentrel_api.modules.monitoring import service
from agentrel_api.modules.monitoring.models import Finding, Monitor, OnlineEvaluation

KIND = "error_budget"
DAYS = 30
NEED = 5  # measured in ADR-0053: with 1, an agent within its budget is told of in one month out of ten


class Rule(NamedTuple):
    speed: str  # the finding it opens
    said: str
    long: timedelta
    short: timedelta
    burn: float  # times the allowed rate


H = timedelta(hours=1)
RULES = (
    Rule("fast", "the last hour", H, H / 12, 14.4),
    Rule("fast", "the last 6 hours", 6 * H, H / 2, 6),
    Rule("slow", "the last 3 days", 72 * H, 6 * H, 1),
    Rule("slow", f"the last {DAYS} days", DAYS * 24 * H, 6 * H, 1),
)
SEVERITY = {"fast": "high", "slow": "medium"}


def limit(allowed: float, burn: float) -> float:
    """The rate a rule looks for. With much allowed, 14.4 times that is more than everything: then half way
    from the allowed rate to every trace failing."""
    return min(burn * allowed, (1 + allowed) / 2)


def _since(start: datetime, now: datetime) -> ColumnElement[bool]:
    """When the trace began, or when it was checked if it does not say; in terms an index knows."""
    began, checked = OnlineEvaluation.trace_started_at, OnlineEvaluation.created_at
    return or_(and_(began >= start, began <= now), and_(began.is_(None), checked >= start, checked <= now))


def counts(
    db: Session, m: Monitor, lengths: Sequence[timedelta], now: datetime, after: datetime | None = None
) -> dict[timedelta, tuple[int, int]]:
    """(decided, failed) in the time before `now`, for each length, not before `after`."""
    at = func.coalesce(OnlineEvaluation.trace_started_at, OnlineEvaluation.created_at)
    starts = [max(now - x, after) if after else now - x for x in lengths]
    columns = [
        c
        for start in starts
        for c in (
            func.count().filter(at >= start),
            func.count().filter(at >= start, OnlineEvaluation.status == "failed"),
        )
    ]
    row = db.execute(select(*columns).where(service._decided_filter(m), _since(min(starts), now))).one()
    return {x: (row[2 * i], row[2 * i + 1]) for i, x in enumerate(lengths)}


def _rate(n: int, failed: int) -> float:
    return failed / n if n else 0.0


def _resolved_at(db: Session, m: Monitor) -> datetime | None:
    """What a person has dealt with does not open the finding again."""
    return db.scalar(
        select(func.max(Finding.updated_at)).where(
            Finding.monitor_id == m.id, Finding.kind == KIND, Finding.status == "resolved"
        )
    )


def burning(db: Session, m: Monitor, now: datetime) -> tuple[Rule, tuple[int, int], datetime] | None:
    """The first rule that applies, its counts and since when they are. The short windows are read first: with
    nothing wrong, the last six hours are all that is read."""
    allowed = m.max_failure_rate
    if allowed is None:
        return None
    after = _resolved_at(db, m)
    seen = counts(db, m, [r.short for r in RULES] + [r.long for r in RULES[:2]], now, after)
    for r in RULES:
        if _rate(*seen[r.short]) <= limit(allowed, r.burn):
            continue
        if r.long not in seen:
            seen |= counts(db, m, [r.long], now, after)
        n, failed = seen[r.long]
        ci = wilson_interval(failed, n)
        if failed >= NEED and ci and ci[0] > limit(allowed, r.burn):
            start = now - r.long
            return r, (n, failed), max(start, after) if after else start
    return None


def _pct(v: float) -> str:
    return f"{v * 100:.3g}%"


def check(db: Session, m: Monitor) -> Finding | None:
    """Opens or updates the finding when the budget is used up too fast."""
    now = utcnow()
    hit = burning(db, m, now)
    if hit is None or m.max_failure_rate is None:
        return None
    rule, (n, failed), start = hit
    if rule.speed == "slow" and service.live_finding(db, m, KIND, "fast") is not None:
        return None  # the same failures, already told and with more urgency
    rate, ci = _rate(n, failed), wilson_interval(failed, n)
    rows = db.execute(
        select(OnlineEvaluation.trace_id, OnlineEvaluation.checks)
        .where(service._decided_filter(m), _since(start, now), OnlineEvaluation.status == "failed")
        .order_by(OnlineEvaluation.trace_started_at.desc().nulls_last())
        .limit(200)
    ).all()
    failing = Counter(
        c.get("control") or c["evaluator"]
        for r in rows
        for c in r.checks
        if c.get("required") and c.get("status") == "FAIL"
    )
    burn = rate / m.max_failure_rate
    ev = {
        "allowed": m.max_failure_rate,
        "window": rule.said,
        "burn": round(burn, 1),
        "days_a_budget_lasts": round(DAYS / burn, 1),
        "current": {
            "n": n,
            "failed": failed,
            "rate": rate,
            "ci95": list(ci) if ci else None,
            "from": start.isoformat(),
            "to": now.isoformat(),
        },
        "failing_checks": dict(failing.most_common()),
        "monitor_version": m.version,
    }
    title = f"{m.name}: {_pct(rate)} of traces failed in {rule.said}, {_pct(m.max_failure_rate)} are allowed"
    return service.open_finding(
        db, m, KIND, rule.speed, title, SEVERITY[rule.speed], ev, [r.trace_id for r in rows]
    )


def status(db: Session, m: Monitor) -> dict[str, Any] | None:
    """How much of the 30 days' budget is used, for the console and the API."""
    allowed = m.max_failure_rate
    if allowed is None:
        return None
    now = utcnow()
    lengths = [r.long for r in RULES]
    seen = counts(db, m, lengths, now)
    n, failed = seen[RULES[-1].long]
    return {
        "allowed": allowed,
        "days": DAYS,
        "monitor_version": m.version,
        "decided": n,
        "failed": failed,
        "may_fail": round(allowed * n, 1),
        "used": round(failed / (allowed * n), 4) if n else None,
        "windows": [
            {
                "window": r.said,
                "hours": r.long / H,
                "decided": seen[r.long][0],
                "failed": seen[r.long][1],
                "rate": _rate(*seen[r.long]) if seen[r.long][0] else None,
                "opens_above": limit(allowed, r.burn),
            }
            for r in RULES
        ],
    }
