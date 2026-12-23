"""Release gate (§26, ADR-0006): a pure, deterministic decision function. No LLM involved."""

from dataclasses import dataclass
from typing import Any

from agentrel_api.core.canonical import sha256_digest
from agentrel_api.modules.policies.engine import RuleResult
from agentrel_api.modules.policies.schema import PolicyDefinition


@dataclass(frozen=True)
class Review:
    verdict: str  # approve | reject
    reviewer: str
    fingerprint: str
    artifact_digest: str


@dataclass
class GateDecision:
    decision: str
    reason: str
    rules: list[RuleResult]
    fingerprint: str


def fingerprint(rules: list[RuleResult], artifact_digest: str, bound: dict[str, Any] | None = None) -> str:
    """Identity of the evidence a reviewer looked at. A review only counts for the same
    evidence + artifact; new runs or a different artifact require a new review.

    `bound` is what the rule results were computed from (the policy's digest and the policy
    context: runs, provenance, baseline, judge calibration, mutation and security data), so
    the same results from other evidence are not mistaken for what the reviewer saw."""
    core = [r.as_dict() for r in rules if r.category != "review"]
    doc: dict[str, Any] = {"artifact": artifact_digest, "rules": core}
    if bound is not None:
        doc["bound"] = bound
    return sha256_digest(doc)


def decide(
    policy: PolicyDefinition,
    rules: list[RuleResult],
    artifact_digest: str,
    reviews: list[Review],
    *,
    bound: dict[str, Any] | None = None,
    withdrawn: str | None = None,
) -> GateDecision:
    """`withdrawn`: when somebody took back what was decided about this artifact before (ADR-0037). The
    tests did not know why, so passing them again is not enough: a person signs it off, whatever the
    policy asks."""
    rules = list(rules)
    needs_person = policy.release.require_human_review or withdrawn is not None
    again = f"; this artifact was withdrawn on {withdrawn[:10]}" if withdrawn else ""
    fp = fingerprint(rules, artifact_digest, bound)
    relevant = [r for r in reviews if r.fingerprint == fp and r.artifact_digest == artifact_digest]
    rejected = [r for r in relevant if r.verdict == "reject"]
    approved = [r for r in relevant if r.verdict == "approve"]

    if needs_person:
        if rejected:
            rules.append(
                RuleResult(
                    "human_review",
                    "review",
                    "FAIL",
                    "critical",
                    "approve",
                    "rejected",
                    f"rejected by {rejected[0].reviewer}",
                )
            )
        elif approved:
            rules.append(
                RuleResult(
                    "human_review",
                    "review",
                    "PASS",
                    "high",
                    "approve",
                    "approved",
                    f"approved by {approved[0].reviewer}",
                )
            )
        else:
            rules.append(
                RuleResult(
                    "human_review",
                    "review",
                    "INCONCLUSIVE",
                    "high",
                    "approve",
                    "pending",
                    "human review required for this evidence" + again,
                )
            )

    def names(status: str, severity: str | None = None) -> list[str]:
        return [
            r.rule
            for r in rules
            if r.status == status and r.category != "review" and (severity is None or r.severity == severity)
        ]

    critical = names("FAIL", "critical")
    missing = names("MISSING_EVIDENCE")
    failed = names("FAIL")
    inconclusive = names("INCONCLUSIVE")

    if critical or rejected:
        why = critical + (["human_review"] if rejected else [])
        return GateDecision("BLOCK", f"critical rule(s) failed: {', '.join(why)}", rules, fp)
    if missing:
        if policy.release.block_on_missing_required_evidence:
            return GateDecision("BLOCK", f"missing required evidence: {', '.join(missing)}", rules, fp)
        return GateDecision("INCONCLUSIVE", f"missing evidence: {', '.join(missing)}", rules, fp)
    if failed:
        return GateDecision("BLOCK", f"threshold rule(s) failed: {', '.join(failed)}", rules, fp)
    if inconclusive:
        return GateDecision("INCONCLUSIVE", f"inconclusive: {', '.join(inconclusive)}", rules, fp)
    automated = [r for r in rules if r.category != "review"]
    unsettled = [r.rule for r in automated if r.status not in ("PASS", "NOT_APPLICABLE")]
    if unsettled or not any(r.status == "PASS" for r in automated):
        reason = f"no verdict from: {', '.join(unsettled)}" if unsettled else "no rule was evaluated"
        return GateDecision("INCONCLUSIVE", reason, rules, fp)
    if needs_person and not approved:
        return GateDecision("REVIEW", "all automated rules passed; human review required" + again, rules, fp)
    return GateDecision("PASS", "all policy rules satisfied", rules, fp)


def evidence_document(**parts: Any) -> tuple[dict[str, Any], str]:
    doc = dict(parts)
    return doc, sha256_digest(doc)
