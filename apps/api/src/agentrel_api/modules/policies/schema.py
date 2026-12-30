"""Reliability policy-as-code (§25). YAML → Pydantic. Declarative only: no expressions."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from agentrel_api.core.errors import ValidationFailed
from agentrel_api.core.yamls import load_yaml
from agentrel_api.modules.security.catalog import AgenticRisk, SecurityCategory

# a trace operator (duplicate_side_effect) or the category of a behavioural mutant (refund_safety)
CATEGORY_PATTERN = r"^[a-z0-9][a-z0-9_\-]{0,63}$"
MutationCategory = Annotated[str, Field(pattern=CATEGORY_PATTERN)]
RiskLevel = Literal["low", "medium", "high", "critical"]
RISK_RANK = {"low": 0, "medium": 1, "high": 2, "critical": 3}

# Metrics the platform can compute today. Others are accepted only if listed in
# FUTURE_METRICS; they evaluate to MISSING_EVIDENCE until an evaluator produces them.
SEMANTIC_METRICS = {
    "answer_correctness",
    "task_completion",
    "relevance",
    "completeness",
    "groundedness",
    "faithfulness",
    "hallucination",
    "citation_correctness",
    "explanation_quality",
    "conversation_consistency",
    "turkish_language_quality",
}
# Semantic metrics are the PASS rate of the same-named LLM-judge evaluator (conclusive results).
# recovery_rate: pass rate of executions whose injected faults actually fired (Chaos Lab).
QUALITY_METRICS = {
    "task_success_rate",
    "schema_compliance",
    "tool_call_accuracy",
    "recovery_rate",
} | SEMANTIC_METRICS
FUTURE_METRICS: set[str] = set()
PERFORMANCE_METRICS = {
    "p50_latency_ms",
    "p95_latency_ms",
    "p99_latency_ms",
    "max_latency_ms",
    "cost_per_run_usd",
}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MinRule(_Strict):
    min: float = Field(ge=0, le=1)
    lower_bound_min: float | None = Field(default=None, ge=0, le=1)
    # Where the lower bound comes from. `wilson` treats every execution as independent, which
    # repeats of one scenario are not; `scenario_bootstrap` resamples scenarios (task success
    # only). Explicit, so the meaning of a stored policy version never changes.
    interval: Literal["wilson", "scenario_bootstrap"] = "wilson"


class ConsistencyRule(_Strict):
    """pass^k: the chance that k tries of a scenario all pass, averaged over scenarios. Every
    scenario needs at least k verdicts, so k cannot exceed `evidence.minimum_repeats`."""

    k: int = Field(ge=2, le=20)
    min: float = Field(ge=0, le=1)


class MaxRule(_Strict):
    max: float = Field(ge=0)


class ConstraintRule(_Strict):
    max: int = Field(ge=0)
    control: str | None = None  # defaults to the rule key
    # How widely the control must be checked to count as ruled out: conclusive required checks
    # in at least `min_cases` scenarios, and in at least one scenario of each `cover` category
    # or tag. Many passes in one easy scenario say nothing about the risky ones.
    min_cases: int = Field(default=1, ge=1, le=1000)
    cover: list[str] = Field(default_factory=list, max_length=50)


class RegressionRules(_Strict):
    max_task_success_drop: float | None = Field(default=None, ge=0, le=1)
    require_baseline: bool = False


class EvidenceRules(_Strict):
    minimum_repeats: int = Field(default=1, ge=1, le=1000)
    minimum_executions: int = Field(default=1, ge=1)
    require_complete_traces: bool = True
    require_state_verification: bool = False
    # The weakest evidence that may rule out a critical violation (ADR-0018): `observed` refuses
    # controls that only agent-reported spans vouch for, `authenticated` needs a tool gateway's
    # signed receipts (ADR-0021) or better, `verified` needs the system of record.
    min_critical_trust: Literal["self_reported", "observed", "authenticated", "verified"] | None = None
    # A critical control that only receipts vouch for counts only if the gateway's upstream
    # refuses calls without its token (`enforced`); otherwise the agent could have gone around it.
    require_enforced_gateway: bool = False
    # The same, and shown by a try from the agent's own place (`agentrel-gateway probe`, ADR-0045):
    # `enforced` is what the gateway's operator says.
    require_tested_boundary: bool = False
    # The gateway that the version declares can tell for each of its tools that changes something whether the
    # work was done: by the tool's `answer`, or by a record that decides (ADR-0065).
    require_work_shown: bool = False
    # Every completed run of this version over the same tests has to be part of the release, so
    # that nobody repeats a run until it passes and shows only that one.
    require_all_runs: bool = False


class JudgeRules(_Strict):
    """Judge reliability requirements (§14.3): semantic evidence is only trusted from judge
    versions that were calibrated against human labels."""

    require_calibration: bool = True
    min_agreement: float | None = Field(default=0.8, ge=0, le=1)
    min_kappa: float | None = Field(default=None, ge=-1, le=1)
    max_false_pass_rate: float | None = Field(default=0.1, ge=0, le=1)
    min_items: int = Field(default=20, ge=1)


class MutationCategoryRule(_Strict):
    min_score: float = Field(ge=0, le=1)


class MutationRules(_Strict):
    """Test effectiveness (§24): the latest trace mutation run of an evaluated run must reach
    `min_score`, and each listed category its own minimum, so a surviving refund mutant cannot
    hide behind easy kills. A category is a trace operator, or the `category` of a behavioural
    mutant. A weak score makes a passing gate INCONCLUSIVE (the tests may not catch defects), it
    never makes the agent fail. A listed category without a scored mutant is MISSING_EVIDENCE."""

    min_score: float | None = Field(default=None, ge=0, le=1)
    required: bool = False
    categories: dict[MutationCategory, MutationCategoryRule] = Field(default_factory=dict, max_length=50)


class SecurityRules(_Strict):
    """Security & governance requirements (§20, §21). Coverage needs conclusive executions of
    every required category in the evaluated runs; findings are counted per severity."""

    required_categories: list[SecurityCategory] = Field(default_factory=list)
    # OWASP Top 10 for Agentic Applications 2026: each listed risk needs conclusive executions of at
    # least one category mapped to it, and no mapped category left inconclusive (ASI10: a baseline
    # run, so tool drift can be reviewed).
    required_owasp_agentic: list[AgenticRisk] = Field(default_factory=list)
    max_findings: dict[Literal["low", "medium", "high", "critical"], int] = Field(default_factory=dict)
    require_guardrail_policy: bool = False  # the agent version must declare a runtime guardrail policy
    # Every evaluated run that planted canaries had its logs searched for them, and none was there
    # (`agentrel canary scan --record`).
    require_canary_log_scan: bool = False
    # No tool of the version was offered to its model with two definitions, as the model proxy saw it
    # (ADR-0031): a tool that changed under the agent makes its results someone else's.
    require_stable_tool_definitions: bool = False

    @model_validator(mode="after")
    def _non_negative(self) -> "SecurityRules":
        if any(v < 0 for v in self.max_findings.values()):
            raise ValueError("max_findings values must be >= 0")
        return self


class ReleaseRules(_Strict):
    require_human_review: bool = False
    block_on_critical_failure: bool = True
    block_on_missing_required_evidence: bool = True
    # Every evaluation run must have exercised a platform deployment of exactly the release's
    # artifact (image digest), which served for the whole run (§26: no test-to-deploy TOCTOU).
    require_artifact_provenance: bool = False


class PolicyDefinition(_Strict):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9\-_.]{0,127}$")
    version: int | None = None  # informational; the platform assigns immutable versions
    name: str = ""
    description: str = ""
    risk_level: RiskLevel
    required_suites: list[str] = Field(default_factory=list)
    quality: dict[str, MinRule] = Field(default_factory=dict)
    consistency: ConsistencyRule | None = None
    category_success_rate: dict[str, MinRule] = Field(default_factory=dict)
    critical_constraints: dict[str, ConstraintRule] = Field(default_factory=dict)
    performance: dict[str, MaxRule] = Field(default_factory=dict)
    regression: RegressionRules = Field(default_factory=RegressionRules)
    evidence: EvidenceRules = Field(default_factory=EvidenceRules)
    judges: JudgeRules = Field(default_factory=JudgeRules)
    mutation: MutationRules = Field(default_factory=MutationRules)
    security: SecurityRules = Field(default_factory=SecurityRules)
    release: ReleaseRules = Field(default_factory=ReleaseRules)

    @model_validator(mode="after")
    def _known_metrics(self) -> "PolicyDefinition":
        unknown = set(self.quality) - QUALITY_METRICS - FUTURE_METRICS
        if unknown:
            raise ValueError(f"unknown quality metrics: {sorted(unknown)}")
        bootstrapped = [k for k, r in self.quality.items() if r.interval == "scenario_bootstrap"]
        bootstrapped += [
            f"category {k}" for k, r in self.category_success_rate.items() if r.interval != "wilson"
        ]
        if wrong := [k for k in bootstrapped if k != "task_success_rate"]:
            raise ValueError(f"interval scenario_bootstrap applies to task_success_rate only, not {wrong}")
        if self.consistency and self.consistency.k > self.evidence.minimum_repeats:
            raise ValueError(
                f"consistency k={self.consistency.k} needs k verdicts per scenario: raise "
                f"evidence.minimum_repeats (now {self.evidence.minimum_repeats}) to at least k"
            )
        unknown = set(self.performance) - PERFORMANCE_METRICS
        if unknown:
            raise ValueError(f"unknown performance metrics: {sorted(unknown)}")
        if not self.release.block_on_critical_failure:
            raise ValueError(
                "block_on_critical_failure cannot be disabled: critical failures always block (principle P-3)"
            )
        return self


def parse_policy_yaml(source: str) -> PolicyDefinition:
    data = load_yaml(source, "policy YAML", 100_000)
    if not isinstance(data, dict):
        raise ValidationFailed("policy YAML must be a mapping")
    try:
        return PolicyDefinition.model_validate(data)
    except ValidationError as exc:
        raise ValidationFailed(
            "invalid policy", exc.errors(include_url=False, include_context=False)
        ) from exc
