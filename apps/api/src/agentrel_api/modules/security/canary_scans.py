"""Results of `agentrel canary scan --record`: planted secrets looked for in a run's logs.

The platform never sees the logs. It keeps where a value was, never the value or the line, and
accepts only values the run itself planted. A release policy can require the scan
(`security.require_canary_log_scan`).
"""

from typing import Any
from uuid import UUID

from agentrel_guardrails import canaries
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal
from agentrel_api.core.errors import Conflict, ValidationFailed
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.evaluations.models import EvaluationRun, ScenarioExecution
from agentrel_api.modules.security.models import CanaryScan

MAX_FOUND = 1000  # places kept per scan; the total is kept beside them


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FoundIn(_Strict):
    source: str = Field(min_length=1, max_length=500)
    line: int = Field(ge=1)
    lines: int = Field(default=1, ge=1)
    canary: str = Field(pattern=rf"^{canaries.NAME}$")
    execution: str = Field(pattern=r"^[0-9a-f]{8}$")
    forms: list[str] = Field(default_factory=list, max_length=10)


class ScanIn(_Strict):
    sources: list[str] = Field(min_length=1, max_length=1000)
    lines: int = Field(ge=1, le=2**53)  # a scan of nothing is no evidence
    found: list[FoundIn] = Field(default_factory=list, max_length=MAX_FOUND)
    found_total: int | None = Field(default=None, ge=0, le=2**31 - 1)

    @model_validator(mode="after")
    def _counts(self) -> "ScanIn":
        if any(not 1 <= len(s) <= 500 for s in self.sources):
            raise ValueError("a source name has 1 to 500 characters")
        if self.found_total is None:
            self.found_total = len(self.found)
        if self.found_total < len(self.found) or (self.found_total and not self.found):
            raise ValueError("found_total counts the places in `found` and those left out of it")
        if any(f.source not in self.sources for f in self.found):
            raise ValueError("a value was found in a source that is not in `sources`")
        return self


def planted(db: Session, run_id: UUID) -> dict[tuple[str, str], str]:
    """(canary, execution part of its value) -> the case that planted it."""
    rows = db.execute(
        select(ScenarioExecution.id, ScenarioExecution.case_key, ScenarioExecution.case_snapshot["canaries"])
        .where(ScenarioExecution.run_id == run_id, ScenarioExecution.status != "queued")
        .order_by(ScenarioExecution.id)
    )
    return {(name, str(eid)[:8]): key for eid, key, names in rows for name in names or []}


def add(db: Session, p: Principal, run: EvaluationRun, body: ScanIn) -> CanaryScan:
    if run.status not in ("completed", "failed", "cancelled"):
        raise Conflict(f"the run is still {run.status}: scan the logs when it has ended")
    cases = planted(db, run.id)
    if not cases:
        raise ValidationFailed("the run planted no canaries, so a scan of its logs says nothing")
    if alien := [f for f in body.found if (f.canary, f.execution) not in cases]:
        raise ValidationFailed(
            f"canary '{alien[0].canary}' of execution {alien[0].execution} was not planted by this run"
        )

    def clean(text: str) -> str:  # nothing stops a file from being named after a value
        return canaries.mask_text(text)[0]

    scan = CanaryScan(
        workspace_id=p.workspace_id,
        run_id=run.id,
        sources=[clean(s) for s in body.sources],
        lines=body.lines,
        found=[
            {
                **f.model_dump(),
                "source": clean(f.source),
                "forms": [clean(x)[:40] for x in f.forms],
                "case_key": cases[f.canary, f.execution],
            }
            for f in body.found
        ],
        found_total=body.found_total,
        created_by=p.email,
    )
    db.add(scan)
    db.flush()
    record(
        db,
        p,
        "canary_scan.record",
        "evaluation_run",
        run.id,
        data={"scan_id": str(scan.id), "lines": scan.lines, "found": scan.found_total},
    )
    db.commit()
    return scan


def scan_out(s: CanaryScan) -> dict[str, Any]:
    return {
        "id": s.id,
        "status": "FAIL" if s.found_total else "PASS",
        "sources": s.sources,
        "lines": s.lines,
        "found": s.found,
        "found_total": s.found_total,
        "created_by": s.created_by,
        "created_at": s.created_at,
    }


def of_run(db: Session, run_id: UUID) -> dict[str, Any]:
    """The run's scans, newest first, and what they say together: one that found a value stands."""
    rows = db.scalars(
        select(CanaryScan)
        .where(CanaryScan.run_id == run_id)
        .order_by(CanaryScan.created_at.desc(), CanaryScan.id.desc())
    ).all()
    status = None if not rows else "FAIL" if any(s.found_total for s in rows) else "PASS"
    return {
        "status": status,
        "planted": len(planted(db, run_id)),
        "items": [scan_out(s) for s in rows],
    }


def policy_context(db: Session, run_ids: list[UUID]) -> list[dict[str, Any]]:
    """Per evaluated run: how many values it planted, and every scan of its logs."""
    out = []
    for rid in run_ids:
        d = of_run(db, rid)
        out.append(
            {
                "run_id": str(rid),
                "planted": d["planted"],
                "scans": [
                    {
                        "id": str(s["id"]),
                        "sources": s["sources"][:20],
                        "lines": s["lines"],
                        "found_total": s["found_total"],
                        "found": s["found"][:5],
                    }
                    for s in d["items"]
                ],
            }
        )
    return out
