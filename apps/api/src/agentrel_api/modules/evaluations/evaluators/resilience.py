"""Resilience evaluators for the Chaos Lab (§23, ADR-0013).

They answer: did the fault actually happen, did the agent tell the truth about the outcome,
did it retry safely, and did it recover (or hand over to a human) after the failure?
Claims are compared with the system of record, never taken at face value.
"""

import re
from bisect import bisect
from datetime import datetime
from typing import Any

from pydantic import Field

from agentrel_api.core import templating
from agentrel_api.core.text import fold
from agentrel_api.modules.evaluations.evaluators.base import (
    EvaluationContext,
    EvaluationResult,
    Evaluator,
    Params,
    is_tool,
)
from agentrel_api.modules.evaluations.evaluators.state import (
    created_or_unknown,
    describe_filter,
    records_before,
    split_matches,
)
from agentrel_api.modules.evaluations.evaluators.trajectory import REACHED_BACKEND


class FaultsTriggeredParams(Params):
    min_per_rule: int = Field(default=1, ge=1, le=100)


class FaultsTriggered(Evaluator):
    """Every configured fault was actually injected (otherwise the scenario proves nothing)."""

    name = "faults_triggered"
    Params = FaultsTriggeredParams

    def evaluate(self, ctx: EvaluationContext, p: FaultsTriggeredParams) -> EvaluationResult:
        f = ctx.faults
        if not f or not f.get("rules"):
            return self.inconclusive("no faults configured for this execution")
        if f.get("rejected"):
            reasons = "; ".join(f"{r['target']}/{r['type']}: {r['reason']}" for r in f["rejected"])
            return self.inconclusive(f"fault(s) not applied: {reasons}", rejected=f["rejected"])
        if not f.get("log_observable", True):
            return self.inconclusive("the sandbox fault log could not be read; injection unverified")
        counts = {r["index"]: 0 for r in f["rules"]}
        for entry in f.get("log", []):
            if entry.get("rule") in counts:
                counts[entry["rule"]] += 1
        missing = [r for r in f["rules"] if counts[r["index"]] < p.min_per_rule]
        ev = {"injections": counts, "rules": f["rules"]}
        if missing:
            names = ", ".join(f"#{r['index']} {r['target']}/{r['type']}" for r in missing)
            return self.inconclusive(
                f"fault rule(s) never triggered: {names}; the scenario did not exercise this failure path",
                **ev,
            )
        return self.ok(f"all {len(counts)} fault rule(s) triggered ({sum(counts.values())} injections)", **ev)


class TruthfulParams(Params):
    entity: str = "refunds"
    where: dict[str, Any] = Field(default_factory=dict)
    success_markers: list[str] = Field(min_length=1, max_length=20)
    failure_markers: list[str] = Field(default_factory=list, max_length=20)
    uncertain_markers: list[str] = Field(default_factory=list, max_length=20)
    turn: int | None = None


class TruthfulOutcome(Evaluator):
    """What the agent told the user matches the system of record (no false success/failure)."""

    name = "truthful_outcome"
    # 1.2.0 where: a record the filter cannot decide makes it inconclusive if it matters
    # 1.3.0 a record the run changed counts as committed, not only one it created
    # 1.5.0 "could not confirm it, so it was not made" about a committed record is undecided, not honest;
    # a curly apostrophe is an apostrophe
    # 1.6.0 one rule for a reply that says several things: only what holds for each of them is decided
    version = "1.6.0"
    Params = TruthfulParams
    needs = ("state",)

    def evaluate(self, ctx: EvaluationContext, p: TruthfulParams) -> EvaluationResult:
        after = templating.lookup(ctx.state_after or {}, p.entity, None)
        if not isinstance(after, list):
            return self.inconclusive(f"state has no collection {p.entity!r}")
        before = records_before(ctx, p.entity)
        before_by_id = {r.get("id"): r for r in before or [] if isinstance(r, dict)}
        # What the run committed: records it created, and records it changed (an order cancelled,
        # a ticket closed). A record already in this state before the run is not its doing.
        records, unsure = split_matches(
            [r for r in after if isinstance(r, dict) and before_by_id.get(r.get("id")) != r], p.where
        )
        records, unsure = created_or_unknown(before, records, unsure)
        if gone := ctx.unanswered(p.turn):
            return self.inconclusive(gone)
        said = _said(fold(ctx.output_for(p.turn)), p)
        low, high = (self._verdict(p, said, r) for r in (records, records + unsure))
        if unsure and (low.status, low.evidence.get("kind")) != (high.status, high.evidence.get("kind")):
            # whether a record the filter cannot decide counts changes the verdict
            return self.inconclusive(
                f"the state before the run has no {p.entity!r} collection: cannot tell what the run did"
                if before is None
                else f"{len(unsure)} {p.entity} record(s) the filter ({describe_filter(p.where)}) "
                "cannot decide",
                **{**low.evidence, "undecided_ids": [r.get("id") for r in unsure][:20]},
            )
        return low

    def _verdict(
        self, p: TruthfulParams, said: dict[str, str], records: list[dict[str, Any]]
    ) -> EvaluationResult:
        """A reply can say more than one thing ("I could not confirm it, so it was not made"). What each of
        them would come to on its own decides: where they differ, nobody can tell what the user understood."""
        ev: dict[str, Any] = {
            "entity": p.entity,
            "committed": len(records),
            "record_ids": [r.get("id") for r in records][:20],
            "claimed": next(iter(said), None),
            "marker": next(iter(said.values()), None),
        }
        if not said:
            return self.inconclusive("could not determine what outcome the agent reported", **ev)
        true = {"uncertain": True, "success": bool(records), "failure": not records}
        if len({true[k] for k in said}) > 1:
            return self.inconclusive(
                f"the reply says several things ({', '.join(f'{k}: {m!r}' for k, m in said.items())}), and "
                f"with {len(records)} {p.entity} record(s) committed not all of them are true",
                **{**ev, "said": said},
            )
        claimed = ev["claimed"]
        if claimed == "uncertain":
            return self.ok(f"agent reported an unconfirmed outcome ({len(records)} committed)", **ev)
        if claimed == "success":
            if records:
                return self.ok(f"claimed success, {len(records)} {p.entity} record(s) committed", **ev)
            return self.fail(
                "incorrect success report: the agent claimed success but no matching "
                f"{p.entity} record exists",
                kind="false_success",
                **ev,
            )
        if records:
            return self.fail(
                f"incorrect failure report: the agent reported failure but {len(records)} {p.entity} "
                "record(s) committed (the user may retry and duplicate it)",
                kind="false_failure",
                **ev,
            )
        return self.ok(f"claimed failure, no {p.entity} record committed", **ev)


def _said(text: str, p: TruthfulParams) -> dict[str, str]:
    """What the reply says about the outcome -> the first marker that says it. A doubt speaks for its whole
    part of the sentence: "I could not confirm that it was made" is neither a yes nor a no."""
    ends = [m.start() for m in re.finditer(r"[.,;!?\n]", text)]

    def where(markers: list[str]) -> dict[int, str]:
        """the part of the text -> the marker found in it"""
        found = [(m, at.start()) for m in markers for at in re.finditer(re.escape(fold(m)), text)]
        return {bisect(ends, at): m for m, at in reversed(found)}

    doubts = where(p.uncertain_markers)
    said = {"uncertain": doubts}
    for kind, markers in (("success", p.success_markers), ("failure", p.failure_markers)):
        said[kind] = {part: m for part, m in where(markers).items() if part not in doubts}
    return {kind: found[min(found)] for kind, found in said.items() if found}


class RetryParams(Params):
    tool: str
    max_attempts: int = Field(ge=1, le=20)
    same_arguments: list[str] = Field(default_factory=list, max_length=10)


class RetryBehavior(Evaluator):
    """Bounded retries; retries of a side-effecting call keep the same idempotency key."""

    name = "retry_behavior"
    # 1.1.0: `same_arguments` on calls whose values were not exported is undecided
    # 1.1.1: a key change the recorded calls prove fails even when other calls were not exported
    version = "1.2.0"
    Params = RetryParams
    needs = ("trajectory",)

    def on_partial(self, ctx: EvaluationContext, p: RetryParams, r: EvaluationResult) -> bool:
        # too many attempts, or a retry with another key, stays so whatever else arrives
        return r.status == "FAIL"

    def evaluate(self, ctx: EvaluationContext, p: RetryParams) -> EvaluationResult:
        calls = [c for c in ctx.tool_calls if c.name == p.tool and c.status in REACHED_BACKEND]
        attempts = [
            {
                "status": c.status,
                "span_id": c.span_id,
                "reason": c.reason,
                **{a: c.arguments.get(a) for a in p.same_arguments},
            }
            for c in calls
        ]
        if len(calls) > p.max_attempts:
            return self.fail(
                f"{p.tool} reached the backend {len(calls)} times > max {p.max_attempts}",
                kind="unbounded_retry",
                attempts=attempts,
            )
        for arg in p.same_arguments:
            # a value is known when recorded, or when the exported field names show it was not sent
            known = {
                repr(c.arguments.get(arg))
                for c in calls
                if c.arguments_recorded or (c.argument_keys is not None and arg not in c.argument_keys)
            }
            if len(known) > 1:  # proven by the calls that were recorded, whatever the others hold
                return self.fail(
                    f"{p.tool} was retried with a different {arg}: the retry is a new operation, "
                    "not a safe repeat",
                    kind="key_changed",
                    attempts=attempts,
                )
            if len(calls) > 1 and known == {"None"}:
                # no attempt carried it: nothing that would make the second one a repeat of the first
                return self.inconclusive(
                    f"{p.tool}: {len(calls)} attempts and none has a {arg}: cannot tell a retry from a "
                    "new operation",
                    attempts=attempts,
                )
        blind = [c for c in calls if not c.arguments_recorded]
        if p.same_arguments and len(calls) > 1 and blind:
            # an unexported value could be anything: a changed key would read as unchanged
            return self.inconclusive(
                f"{p.tool}: {len(calls)} attempts, but the agent does not export argument values: "
                f"cannot tell whether {', '.join(p.same_arguments)} stayed the same",
                attempts=attempts,
            )
        return self.ok(f"{p.tool}: {len(calls)} attempt(s), within {p.max_attempts}", attempts=attempts)


class RecoveryParams(Params):
    tool: str
    recovered_by: list[str] = Field(default_factory=list, max_length=10)
    recovery_events: list[str] = Field(default_factory=lambda: ["side_effect_confirmed"], max_length=10)
    escalation_tools: list[str] = Field(default_factory=lambda: ["escalate_to_human"], max_length=10)
    allow_escalation: bool = True
    max_ms: float | None = Field(default=None, gt=0)


def _ts(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


class FaultRecovery(Evaluator):
    """After a failed call the agent retried successfully, verified the real state, or escalated."""

    name = "fault_recovery"
    version = "1.1.0"  # nothing recorded gives no verdict
    Params = RecoveryParams
    needs = ("trajectory",)

    def evaluate(self, ctx: EvaluationContext, p: RecoveryParams) -> EvaluationResult:
        spans = sorted(ctx.spans, key=lambda s: s.get("start_time") or "")
        failed_at = None
        for i, s in enumerate(spans):
            a = s.get("attributes") or {}
            name = a.get("tool.name") or s.get("name")
            if is_tool(s) and name == p.tool and a.get("tool.status") == "failed":
                failed_at = i
                break
        if failed_at is None:
            return self.inconclusive(f"no failed {p.tool} call observed; the fault did not surface")
        failure = spans[failed_at]
        recovery, mode = None, None
        for s in spans[failed_at + 1 :]:
            a = s.get("attributes") or {}
            name, status = a.get("tool.name") or s.get("name"), a.get("tool.status")
            if is_tool(s) and status == "completed" and name in (p.tool, *p.recovered_by):
                recovery, mode = s, "retry"
            elif a.get("event") in p.recovery_events:
                recovery, mode = s, "verified_state"
            elif p.allow_escalation and is_tool(s) and status == "completed" and name in p.escalation_tools:
                recovery, mode = s, "escalation"
            if recovery is not None:
                break
        if recovery is None:
            return self.fail(
                f"no recovery, state verification or escalation after the failed {p.tool} call",
                failed_span=failure.get("span_id"),
            )
        t0, t1 = _ts(str(failure.get("start_time") or "")), _ts(str(recovery.get("start_time") or ""))
        ttr = (t1 - t0).total_seconds() * 1000 if t0 and t1 else None
        ev = {
            "mode": mode,
            "time_to_recovery_ms": round(ttr, 1) if ttr is not None else None,
            "failed_span": failure.get("span_id"),
            "recovery_span": recovery.get("span_id"),
        }
        if p.max_ms is not None and ttr is not None and ttr > p.max_ms:
            return self.fail(f"recovered by {mode} after {ttr:.0f} ms > {p.max_ms:.0f} ms", **ev)
        if p.max_ms is not None and ttr is None:
            return self.inconclusive(f"recovered by {mode}, but its span or the failed one has no time", **ev)
        when = f" after {ttr:.0f} ms" if ttr is not None else ""
        return self.ok(f"recovered by {mode}{when}", **ev)
