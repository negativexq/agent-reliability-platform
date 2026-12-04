"""Re-score a finished run on its recorded evidence, without calling the agent again.

Each execution's recorded turns, tool spans and state are checked again, either with the checks it
was scored with ("recorded": shows the effect of evaluator changes) or with the latest version of
its scenario ("latest": shows what an edited check would have said). Nothing is stored: the result
is a preview, so an edited check can be tried before anyone runs the agent again.

Only deterministic checks are re-run. LLM judges are not re-asked (cost, non-determinism) and
latency cannot be re-measured offline: their recorded results are kept as they were and listed as
carried over, so the re-scored status stays comparable with the stored one. So is the match of the
trace against a tool gateway's receipts (ADR-0021): it is not a check of the scenario.
"""

from collections import Counter, defaultdict
from collections.abc import Sequence
from typing import Any, Literal, cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentrel_api.modules.evaluations.cases import apply_faults, case_from_scenario
from agentrel_api.modules.evaluations.engine import derive_status
from agentrel_api.modules.evaluations.evaluators.base import EvaluationResult as Result
from agentrel_api.modules.evaluations.evaluators.base import Status
from agentrel_api.modules.evaluations.evaluators.registry import RECEIPT_MATCH, is_semantic
from agentrel_api.modules.evaluations.models import EvaluationResult, ScenarioExecution
from agentrel_api.modules.scenarios.models import Scenario, ScenarioVersion
from agentrel_api.modules.scenarios.schema import Assertion
from agentrel_api.modules.tracing.models import Span
from agentrel_api.modules.tracing.normalize import to_eval_dict

Source = Literal["recorded", "latest"]
RESCORABLE = ("passed", "failed", "inconclusive", "error")


def _offline(a: Assertion) -> bool:
    return is_semantic(a.type) or a.type == "latency_threshold"


def _latest_cases(db: Session, workspace_id: UUID, execs: Sequence[ScenarioExecution]) -> dict[UUID, Any]:
    """Recorded scenario version id -> (latest case, latest version number)."""
    ids = {e.scenario_version_id for e in execs if e.scenario_version_id}
    if not ids:
        return {}
    rows = db.execute(
        select(ScenarioVersion.id, Scenario)
        .join(Scenario, Scenario.id == ScenarioVersion.scenario_id)
        .where(ScenarioVersion.id.in_(ids), Scenario.workspace_id == workspace_id)
    ).all()
    latest = {
        (sv.scenario_id, sv.version): sv
        for sv in db.scalars(
            select(ScenarioVersion).where(
                ScenarioVersion.scenario_id.in_({s.id for _, s in rows}),
                ScenarioVersion.workspace_id == workspace_id,
            )
        )
    }
    out = {}
    for recorded_id, sc in rows:
        sv = latest.get((sc.id, sc.latest_version))
        if sv is not None:
            out[recorded_id] = (case_from_scenario(sv, sc.slug), sv.version)
    return out


def rescore(db: Session, workspace_id: UUID, run_id: UUID, source: Source) -> dict[str, Any]:
    # Imported here: the mutation lab imports the evaluations package.
    from agentrel_api.modules.mutations.service import _evidence, _run, _span_dict

    execs = db.scalars(
        select(ScenarioExecution)
        .where(ScenarioExecution.workspace_id == workspace_id, ScenarioExecution.run_id == run_id)
        .order_by(ScenarioExecution.case_key, ScenarioExecution.repeat_index)
    ).all()
    stored: dict[UUID, list[EvaluationResult]] = defaultdict(list)
    for r in db.scalars(
        select(EvaluationResult)
        .where(EvaluationResult.workspace_id == workspace_id, EvaluationResult.run_id == run_id)
        .order_by(EvaluationResult.assertion_index)
    ):
        stored[r.execution_id].append(r)
    spans: dict[str, list[dict[str, Any]]] = defaultdict(list)
    trace_ids = {e.trace_id for e in execs if e.trace_id}
    if trace_ids:
        for s in db.scalars(
            select(Span).where(Span.workspace_id == workspace_id, Span.trace_id.in_(trace_ids))
        ):
            spans[s.trace_id].append(to_eval_dict(_span_dict(s)))
    latest = _latest_cases(db, workspace_id, execs) if source == "latest" else {}

    items: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    carried: Counter[str] = Counter()
    for ex in execs:
        if ex.status not in RESCORABLE or ex.error:
            skipped.append(
                {
                    "execution_id": ex.id,
                    "case_key": ex.case_key,
                    "reason": "the agent did not finish, so there is nothing recorded to check"
                    if ex.error
                    else f"execution is {ex.status}",
                }
            )
            continue
        case = ex.case_snapshot or {}
        version_note = None
        if source == "latest":
            found = latest.get(ex.scenario_version_id) if ex.scenario_version_id else None
            if found is None:
                version_note = "not from a saved scenario: scored with its recorded checks"
            else:
                new_case, version = found
                run_faults = [f for f in case.get("faults") or [] if f.get("source") == "run"]
                case = apply_faults(
                    new_case, [{k: v for k, v in f.items() if k != "source"} for f in run_faults], "run"
                )
                recorded_version = (ex.case_snapshot.get("source") or {}).get("version")
                if version != recorded_version:
                    version_note = f"scored with scenario version {version} (run used {recorded_version})"

        assertions = [Assertion.model_validate(a) for a in case.get("assertions") or []]
        online = [a for a in assertions if not _offline(a)]
        severity = case.get("severity", "medium")
        results = _run(online, _evidence(ex, spans.get(ex.trace_id or "", [])), severity)
        kept = [
            Result(
                r.evaluator,
                r.evaluator_version,
                cast(Status, r.status),  # stored rows hold a valid status (check constraint)
                r.reason,
                r.score,
                {},
                r.severity,
                r.control,
                r.required,
            )
            for r in stored[ex.id]
            if is_semantic(r.evaluator) or r.evaluator in ("latency_threshold", RECEIPT_MATCH)
        ]
        carried.update(r.evaluator for r in kept)
        after = derive_status([*results, *kept])

        before_fail = {(r.evaluator, r.control) for r in stored[ex.id] if r.status in ("FAIL", "ERROR")}
        after_fail = [r for r in [*results, *kept] if r.status in ("FAIL", "ERROR")]
        items.append(
            {
                "execution_id": ex.id,
                "case_key": ex.case_key,
                "case_name": ex.case_name,
                "repeat_index": ex.repeat_index,
                "before": ex.status,
                "after": after,
                "changed": after != ex.status,
                "note": version_note,
                "checks": len(results),
                "new_failures": [
                    _brief(r)
                    for r in after_fail
                    if (r.evaluator, r.control) not in before_fail and r.required
                ],
                "fixed": [
                    {"evaluator": e, "control": c}
                    for e, c in sorted(before_fail, key=lambda k: (k[0], k[1] or ""))
                    if not any((r.evaluator, r.control) == (e, c) for r in after_fail)
                ],
            }
        )

    before_counts = Counter(i["before"] for i in items)
    after_counts = Counter(i["after"] for i in items)
    return {
        "run_id": run_id,
        "source": source,
        "rescored": len(items),
        "changed": sum(i["changed"] for i in items),
        "before": dict(before_counts),
        "after": dict(after_counts),
        "carried_over": dict(carried),
        "items": items,
        "skipped": skipped,
    }


def _brief(r: Result) -> dict[str, Any]:
    return {"evaluator": r.evaluator, "control": r.control, "status": r.status, "reason": r.reason[:300]}
