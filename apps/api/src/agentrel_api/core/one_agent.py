"""API keys that are held to one agent (ADR-0052).

Two things hold such a key, and each would do for most routes alone:

- **A list of routes** (`ROUTES`). It works on nothing else, so a route that is added later is closed to it.
- **The rows its request can see.** The database session of the request adds "of this agent" to every
  query, whether a handler lists rows, looks one up by its id, or checks an id that came in the body. A row
  of another agent is then not found, and the answer does not say that it is there.

What belongs to no agent stays readable where a route on the list shows it: policies, and scenarios, test
suites and datasets that name no agent."""

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from typing import Any
from uuid import UUID

from sqlalchemy import event, false, or_, select
from sqlalchemy.orm import ORMExecuteState, Session
from sqlalchemy.orm.util import LoaderCriteriaOption

from agentrel_api.core.db import Base

# method and path of the routes such a key works on
ROUTES = frozenset(
    {
        ("GET", path)
        for path in (
            "/me",
            "/workspace",
            "/agents",
            "/agents/{agent_id}",
            "/agent-versions/{version_id}",
            "/evaluators",
            "/scenarios",
            "/scenarios/{scenario_id}",
            "/test-suites",
            "/test-suites/{suite_id}",
            "/test-suites/{suite_id}/approval",
            "/datasets",
            "/datasets/{dataset_id}",
            "/dataset-versions/{version_id}/items",
            "/dataset-versions/{version_id}/approval",
            "/evaluation-runs",
            "/evaluation-runs/{run_id}",
            "/evaluation-runs/{run_id}/failure-groups",
            "/evaluation-runs/{run_id}/executions",
            "/evaluation-runs/{run_id}/security",
            "/evaluation-runs/{run_id}/canary-scans",
            "/scenario-executions/{execution_id}",
            "/scenario-executions/{execution_id}/regression-draft",
            "/compare/runs",
            "/security/findings",
            "/policies",
            "/policies/{policy_id}",
            "/releases",
            "/releases/{release_id}",
            "/releases/{release_id}/tool-drift",
            "/releases/{release_id}/components",
            "/releases/{release_id}/evidence",
            "/releases/{release_id}/attestation",
            "/attestation-keys",
            "/deployments",
            "/deployments/{dep_id}",
            "/traces",
            "/traces/{trace_id}",
            "/monitors",
            "/monitors/{ref}",
            "/monitors/{ref}/budget",
            "/online-evaluations",
            "/online-evaluations/{evaluation_id}/regression-draft",
            "/findings",
            "/findings/{finding_id}",
            "/incidents",
            "/incidents/{key}",
        )
    }
    | {
        # what a pipeline does. Not here: policies, scenarios and suites. Who may write those can loosen
        # what the agent is measured by
        ("POST", "/agents/{agent_id}/versions"),
        ("POST", "/agent-versions/{version_id}/health"),
        ("POST", "/scenarios/validate"),
        ("POST", "/evaluation-runs"),
        ("POST", "/evaluation-runs/{run_id}/cancel"),
        ("POST", "/evaluation-runs/{run_id}/canary-scans"),
        ("POST", "/releases"),
        ("POST", "/releases/{release_id}/evaluate"),
    }
)

# Rows of no agent. No route on the list gives away more of them than any member may know.
OF_THE_WORKSPACE = frozenset(
    {
        "Workspace",
        "User",
        "Membership",
        "ApiKey",
        "ConsoleSession",
        "SignInFailures",
        "AccessLink",
        "AuditEvent",
        "AuditLink",
        "AuditCheckpoint",
        "AlertChannel",
        "AlertRule",
        "AlertDelivery",
        "Environment",
        "Job",
        "Judge",
        "JudgeVersion",
        "CalibrationSet",
        "CalibrationItem",
        "CalibrationRun",
        "CalibrationResult",
        "ModelProvider",
        "ModelPrice",
        "Policy",
        "PolicyVersion",
        "PolicyApproval",
        "TestApproval",
        "ArtifactWithdrawal",
    }
)
# Rows with an agent of their own, and no way here to tell which: never shown.
NEVER = frozenset({"TraceSession"})
# Tests may name no agent: then they are everybody's.
OR_NOBODYS = frozenset({"Scenario", "TestSuite", "Dataset"})
# Rows that belong to a row of another table: the column, and that table's class.
THROUGH = {
    "Annotation": ("task_id", "AnnotationTask"),
    "AnnotationTask": ("run_id", "EvaluationRun"),
    "AnsweringModel": ("agent_version_id", "AgentVersion"),
    "CanaryScan": ("run_id", "EvaluationRun"),
    "ChainEvent": ("gateway_ref", "Gateway"),
    "DatasetItem": ("dataset_version_id", "DatasetVersion"),
    "DatasetVersion": ("dataset_id", "Dataset"),
    "DeploymentEvent": ("deployment_id", "Deployment"),
    "EvaluationResult": ("run_id", "EvaluationRun"),
    "EvaluationRun": ("agent_version_id", "AgentVersion"),
    "GatewayCheckpoint": ("gateway_ref", "Gateway"),
    "GatewayKey": ("gateway_ref", "Gateway"),
    "IncidentEvent": ("incident_id", "Incident"),
    "MutationResult": ("mutation_run_id", "MutationRun"),
    "MutationRun": ("agent_version_id", "AgentVersion"),
    "OnlineEvaluation": ("agent_version_id", "AgentVersion"),
    "Release": ("agent_version_id", "AgentVersion"),
    "ReleaseDecision": ("release_id", "Release"),
    "ReleaseReview": ("release_id", "Release"),
    "RunToolSet": ("agent_version_id", "AgentVersion"),
    "ScenarioExecution": ("run_id", "EvaluationRun"),
    "ScenarioVersion": ("scenario_id", "Scenario"),
    "SuiteScenario": ("suite_id", "TestSuite"),
    "ToolReceipt": ("gateway_ref", "Gateway"),
    "Trace": ("agent_version_id", "AgentVersion"),
    "UpstreamKey": ("gateway_ref", "Gateway"),
}
_HELD = "held_to_agent"  # in `Session.info`


def _of_the_agent(name: str, row: Any, agent: UUID) -> Any:
    """The condition under which `row`, of the class `name`, is the agent's. The tables it looks into get
    a name of their own, so they are never taken for the same table in the query they are added to."""
    if name in NEVER:
        return false()
    if name == "Agent":
        return row.id == agent
    if name in OR_NOBODYS:
        return or_(row.agent_id == agent, row.agent_id.is_(None))
    if name == "Span":
        t = _classes()["Trace"].__table__.alias()
        return (
            select(t.c.id)
            .where(t.c.workspace_id == row.workspace_id, t.c.trace_id == row.trace_id)
            .where(_of_the_agent("Trace", t.c, agent))
            .correlate(row)
            .exists()
        )
    if name in THROUGH:
        column, parent = THROUGH[name]
        t = _classes()[parent].__table__.alias()
        return getattr(row, column).in_(select(t.c.id).where(_of_the_agent(parent, t.c, agent)))
    return row.agent_id == agent


@lru_cache
def _classes() -> dict[str, Any]:
    return {m.class_.__name__: m.class_ for m in Base.registry.mappers}


class _Own(LoaderCriteriaOption):
    """SQLAlchemy's `with_loader_criteria`, also right for a table that is joined under another name: there
    it leaves the condition on the table's own name, which is a wrong row or no row of the query at all."""

    # what a cached statement is found by: the same as for the option it extends
    _traverse_internals = LoaderCriteriaOption._traverse_internals
    _cache_key_traversal = LoaderCriteriaOption._traverse_internals

    def _resolve_where_criteria(self, ext_info: Any) -> Any:
        condition = super()._resolve_where_criteria(ext_info)
        return ext_info._adapt_element(condition) if ext_info.is_aliased_class else condition


@lru_cache(maxsize=256)
def _criteria(agent: UUID) -> tuple[Any, ...]:
    return tuple(
        _Own(c, _of_the_agent(name, c, agent), include_aliases=True)
        for name, c in _classes().items()
        if name not in OF_THE_WORKSPACE
    )


def hold(db: Session, agent: UUID) -> None:
    """From here on `db` finds only what belongs to `agent`, or to nobody."""
    db.info[_HELD] = agent


@contextmanager
def seeing_all(db: Session) -> Iterator[None]:
    """For a decision that must not depend on who asks for it. What it was asked about has been looked up
    before, under the key's own limits."""
    agent = db.info.pop(_HELD, None)
    try:
        yield
    finally:
        if agent is not None:
            db.info[_HELD] = agent


@event.listens_for(Session, "do_orm_execute")
def _only_its_own(state: ORMExecuteState) -> None:
    agent = state.session.info.get(_HELD)
    if agent is not None and state.is_select and not state.is_column_load:
        state.statement = state.statement.options(*_criteria(agent))
