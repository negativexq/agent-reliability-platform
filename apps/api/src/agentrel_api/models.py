"""Import every model so SQLAlchemy metadata (and Alembic) sees all tables."""

from agentrel_api.core.db import Base
from agentrel_api.modules.agents.models import Agent, AgentVersion
from agentrel_api.modules.alerts.models import AlertChannel, AlertDelivery, AlertRule
from agentrel_api.modules.annotations.models import Annotation, AnnotationTask
from agentrel_api.modules.approvals.models import ApprovalRequest
from agentrel_api.modules.audit.models import AuditCheckpoint, AuditEvent, AuditLink
from agentrel_api.modules.datasets.models import Dataset, DatasetItem, DatasetVersion
from agentrel_api.modules.deployments.models import Deployment, DeploymentEvent, Environment
from agentrel_api.modules.evaluations.models import (
    EvaluationResult,
    EvaluationRun,
    ScenarioExecution,
)
from agentrel_api.modules.experiments.models import Experiment
from agentrel_api.modules.gateways.models import (
    AgentStop,
    ChainEvent,
    Gateway,
    GatewayCheckpoint,
    GatewayKey,
    ToolReceipt,
)
from agentrel_api.modules.identity.models import (
    AccessLink,
    ApiKey,
    ConsoleSession,
    Membership,
    SignInFailures,
    User,
    Workspace,
)
from agentrel_api.modules.judges.models import (
    CalibrationItem,
    CalibrationResult,
    CalibrationRun,
    CalibrationSet,
    Judge,
    JudgeVersion,
)
from agentrel_api.modules.llm.models import ModelPrice, ModelProvider
from agentrel_api.modules.model_proxy.models import ModelProxy, ModelRequest, ModelToolSet, RunToolSet
from agentrel_api.modules.monitoring.models import (
    AnsweringModel,
    Finding,
    Incident,
    IncidentEvent,
    Monitor,
    OnlineEvaluation,
)
from agentrel_api.modules.mutations.models import MutationResult, MutationRun
from agentrel_api.modules.policies.models import Policy, PolicyVersion
from agentrel_api.modules.releases.models import (
    ArtifactWithdrawal,
    Release,
    ReleaseDecision,
    ReleaseReview,
)
from agentrel_api.modules.scenarios.models import (
    Scenario,
    ScenarioVersion,
    SuiteScenario,
    TestApproval,
    TestSuite,
)
from agentrel_api.modules.security.models import CanaryScan, SecurityFinding
from agentrel_api.modules.tracing.models import Span, Trace, TraceSession
from agentrel_api.workers.models import Job

__all__ = [
    "AnsweringModel",
    "Base",
    "CanaryScan",
    "AgentStop",
    "ChainEvent",
    "Gateway",
    "GatewayCheckpoint",
    "GatewayKey",
    "ToolReceipt",
    "ModelProxy",
    "ModelRequest",
    "ModelToolSet",
    "RunToolSet",
    "Agent",
    "AgentVersion",
    "AuditCheckpoint",
    "AuditEvent",
    "AuditLink",
    "Dataset",
    "DatasetItem",
    "DatasetVersion",
    "EvaluationResult",
    "EvaluationRun",
    "ScenarioExecution",
    "AccessLink",
    "ApiKey",
    "ConsoleSession",
    "SignInFailures",
    "Membership",
    "User",
    "Workspace",
    "Policy",
    "PolicyVersion",
    "Release",
    "ArtifactWithdrawal",
    "ReleaseDecision",
    "ReleaseReview",
    "Scenario",
    "ScenarioVersion",
    "SuiteScenario",
    "TestApproval",
    "TestSuite",
    "Span",
    "Trace",
    "TraceSession",
    "Job",
    "Annotation",
    "AnnotationTask",
    "Experiment",
    "CalibrationItem",
    "CalibrationResult",
    "CalibrationRun",
    "CalibrationSet",
    "Judge",
    "JudgeVersion",
    "ModelPrice",
    "ModelProvider",
    "Finding",
    "Incident",
    "IncidentEvent",
    "Monitor",
    "OnlineEvaluation",
    "MutationResult",
    "MutationRun",
    "ApprovalRequest",
    "SecurityFinding",
    "Environment",
    "Deployment",
    "DeploymentEvent",
    "AlertChannel",
    "AlertRule",
    "AlertDelivery",
]
