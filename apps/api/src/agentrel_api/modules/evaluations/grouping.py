"""Failure groups: the same cause, failing in many places, shown once.

Failed and errored checks are grouped by (evaluator, control, reason signature). The signature is
the reason text with its variable parts (numbers, quoted values, ids, paths) replaced by
placeholders, so "refunds: 1 matching side effects, expected 0" on ORD-200 and on ORD-310 land in
the same group. Grouping is deterministic: no model decides what belongs together.
Executions that errored before any check ran are grouped by their error text the same way.
"""

import re
from collections import defaultdict
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentrel_api.modules.evaluations.models import EvaluationResult, ScenarioExecution

SEVERITY_RANK = {"low": 0, "medium": 1, "high": 2, "critical": 3}
SAMPLES = 5

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I), "<id>"),
    # Quoted free text (customer messages, expected phrases) varies per case; quoted single tokens
    # such as tool names identify the cause and are kept.
    (re.compile(r"(['\"`])(?:(?!\1).)*\s(?:(?!\1).)*\1"), "<text>"),
    (re.compile(r"\b[A-Z]{1,6}-\d+\b"), "<ref>"),  # ORD-200, C-1001, RF-000070
    (re.compile(r"\[[^\]]{0,80}\]"), "[…]"),
    (re.compile(r"\b\d+(?:[.,]\d+)*\b"), "<n>"),
    (re.compile(r"\s+"), " "),
]


def signature(text: str) -> str:
    """The reason with its variable parts removed: what stays the same when the cause is the same."""
    s = (text or "").splitlines()[0][:400] if text else ""
    for pattern, repl in _PATTERNS:
        s = pattern.sub(repl, s)
    return s.strip()


def failure_groups(db: Session, workspace_id: UUID, run_id: UUID) -> dict[str, Any]:
    rows = db.execute(
        select(EvaluationResult, ScenarioExecution.case_key, ScenarioExecution.case_name)
        .join(ScenarioExecution, ScenarioExecution.id == EvaluationResult.execution_id)
        .where(
            EvaluationResult.workspace_id == workspace_id,
            EvaluationResult.run_id == run_id,
            EvaluationResult.status.in_(("FAIL", "ERROR")),
        )
        .order_by(ScenarioExecution.case_key, ScenarioExecution.repeat_index)
    ).all()
    groups: dict[tuple[str, str | None, str], dict[str, Any]] = {}
    for r, case_key, case_name in rows:
        key = (r.evaluator, r.control, signature(r.reason))
        g = groups.get(key)
        if g is None:
            g = groups[key] = _new(r.evaluator, r.control, key[2], r.reason, r.severity, r.required)
        _add(g, r.execution_id, case_key, case_name, r.severity, r.status, r.required)

    errored = db.execute(
        select(
            ScenarioExecution.id,
            ScenarioExecution.case_key,
            ScenarioExecution.case_name,
            ScenarioExecution.error,
        )
        .where(
            ScenarioExecution.workspace_id == workspace_id,
            ScenarioExecution.run_id == run_id,
            ScenarioExecution.status == "error",
        )
        .order_by(ScenarioExecution.case_key)
    ).all()
    with_results = {r.execution_id for r, _, _ in rows}
    for ex_id, case_key, case_name, error in errored:
        if ex_id in with_results:
            continue
        key = ("execution_error", None, signature(error or "execution failed"))
        g = groups.get(key)
        if g is None:
            g = groups[key] = _new("execution_error", None, key[2], error or "execution failed", "high", True)
        _add(g, ex_id, case_key, case_name, "high", "ERROR", True)

    failing_executions = {e for g in groups.values() for e in g["_execs"]}
    out = [_finish(g) for g in groups.values()]
    out.sort(key=lambda g: (not g["required"], -SEVERITY_RANK.get(g["severity"], 0), -g["executions"]))
    # the traces of the sample executions, so a reader can open one without listing the run
    from agentrel_api.modules.tracing.models import Trace

    samples = {e for g in out for e in g["sample_execution_ids"]}
    traces = (
        dict(
            db.execute(
                select(Trace.execution_id, Trace.trace_id).where(
                    Trace.workspace_id == workspace_id, Trace.execution_id.in_(samples)
                )
            ).all()
        )
        if samples
        else {}
    )
    for g in out:
        g["sample_trace_ids"] = [traces[e] for e in g["sample_execution_ids"] if e in traces]
    return {"run_id": run_id, "failing_executions": len(failing_executions), "groups": out}


def _new(
    evaluator: str, control: str | None, sig: str, example: str, severity: str, required: bool
) -> dict[str, Any]:
    return {
        "evaluator": evaluator,
        "control": control,
        "signature": sig,
        "example_reason": example[:500],
        "severity": severity,
        "required": required,
        "statuses": defaultdict(int),
        "_execs": {},
        "_cases": {},
    }


def _add(
    g: dict[str, Any], ex_id: UUID, case_key: str, case_name: str, severity: str, status: str, required: bool
) -> None:
    g["statuses"][status] += 1
    g["_execs"].setdefault(ex_id, case_key)
    g["_cases"].setdefault(case_key, case_name or case_key)
    g["required"] = g["required"] or required
    if SEVERITY_RANK.get(severity, 0) > SEVERITY_RANK.get(g["severity"], 0):
        g["severity"] = severity


def _finish(g: dict[str, Any]) -> dict[str, Any]:
    execs, cases = g.pop("_execs"), g.pop("_cases")
    g["statuses"] = dict(g["statuses"])
    g["key"] = f"{g['evaluator']}|{g['control'] or ''}|{g['signature']}"
    g["executions"] = len(execs)
    g["scenarios"] = [{"case_key": k, "name": n} for k, n in cases.items()]
    g["sample_execution_ids"] = list(execs)[:SAMPLES]
    return g
