import asyncio
import json
import re
from datetime import datetime
from typing import Any
from uuid import UUID

from agentrel_guardrails import load_policy, policy_digest
from pydantic import ValidationError
from sqlalchemy import func, select, true
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from agentrel_api.core.auth import Principal
from agentrel_api.core.canonical import sha256_digest
from agentrel_api.core.config import get_settings
from agentrel_api.core.db import utcnow
from agentrel_api.core.errors import Conflict, Forbidden, NotFound, ValidationFailed, brief_errors
from agentrel_api.modules.agents.models import Agent, AgentVersion
from agentrel_api.modules.agents.schemas import AgentCreate, AgentUpdate, AgentVersionCreate
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.evaluations.models import EvaluationRun
from agentrel_api.modules.gateways.models import AgentStop
from agentrel_api.modules.integrations.base import AdapterError
from agentrel_api.modules.integrations.concurrency import check_group_limit
from agentrel_api.modules.integrations.http_adapter import (
    SdkAdapterConfig,
    build_adapter,
    parse_adapter_config,
)
from agentrel_api.modules.integrations.ssrf import UnsafeEndpoint
from agentrel_api.modules.releases.models import Release, ReleaseDecision


def get_agent(db: Session, p: Principal, agent_id: UUID) -> Agent:
    agent = db.get(Agent, agent_id)
    if agent is None or agent.workspace_id != p.workspace_id:
        raise NotFound("agent not found")
    return agent


def get_version(db: Session, p: Principal, version_id: UUID) -> AgentVersion:
    av = db.get(AgentVersion, version_id)
    if av is None or av.workspace_id != p.workspace_id:
        raise NotFound("agent version not found")
    return av


def create_agent(db: Session, p: Principal, body: AgentCreate) -> Agent:
    agent = Agent(
        workspace_id=p.workspace_id,
        integration_method=body.integration_method,
        **body.model_dump(exclude={"integration_method"}),
    )
    db.add(agent)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise Conflict(f"agent '{body.slug}' already exists") from exc
    record(db, p, "agent.create", "agent", agent.id, data=body.model_dump())
    db.commit()
    return agent


def ensure_active(db: Session, agent_id: UUID) -> None:
    """An archived agent keeps its history but takes no new work (runs, versions, releases,
    deployments) until it is restored. Rollbacks stay possible."""
    agent = db.get(Agent, agent_id)
    if agent is not None and agent.archived_at is not None:
        raise Conflict(f"agent '{agent.slug}' is archived; restore it before starting new work")


def update_agent(db: Session, p: Principal, agent: Agent, body: AgentUpdate) -> Agent:
    """Changes descriptive metadata. Release decisions already made keep the risk level they
    were made under (they are immutable); a new risk level applies to the next gate."""
    changes = {k: v for k, v in body.model_dump(exclude_none=True).items() if getattr(agent, k) != v}
    if not changes:
        return agent
    order = ["low", "medium", "high", "critical"]
    lowered = "risk_level" in changes and order.index(changes["risk_level"]) < order.index(agent.risk_level)
    if lowered and not p.has_role("admin"):
        # The risk level picks the release policy; lowering it would loosen the gate.
        raise Forbidden("lowering an agent's risk level needs the admin role")
    before = {k: getattr(agent, k) for k in changes}
    for k, v in changes.items():
        setattr(agent, k, v)
    agent.updated_at = utcnow()
    record(
        db,
        p,
        "agent.update",
        "agent",
        agent.id,
        data={"slug": agent.slug, "before": before, "after": changes},
    )
    db.commit()
    return agent


def _version_count(db: Session, agent: Agent) -> int:
    return db.scalar(select(func.count()).where(AgentVersion.agent_id == agent.id)) or 0


def delete_agent(db: Session, p: Principal, agent: Agent) -> None:
    """Deletes an agent that never got a version. Versions are insert-only (ADR-0005): an agent
    with versions is archived instead, so the evidence that points at them stays intact."""
    n = _version_count(db, agent)
    if n:
        raise Conflict(
            f"'{agent.slug}' has {n} registered version{'s' if n > 1 else ''}, which are kept for the "
            "record, so it cannot be deleted. Archive it instead."
        )
    record(db, p, "agent.delete", "agent", agent.id, data={"slug": agent.slug})
    db.delete(agent)
    db.commit()


def set_archived(db: Session, p: Principal, agent: Agent, archived: bool) -> Agent:
    agent.archived_at = utcnow() if archived else None
    agent.updated_at = utcnow()
    action = "agent.archive" if archived else "agent.restore"
    record(db, p, action, "agent", agent.id, data={"slug": agent.slug})
    db.commit()
    return agent


_GATEWAY_NAME = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _guardrail_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """A declared runtime guardrail policy must be a valid agentrel-guardrails policy; its
    digest becomes part of the immutable version snapshot."""
    gateway = (cfg.get("enforcement") or {}).get("gateway") if isinstance(cfg, dict) else None
    if gateway is not None and not (isinstance(gateway, str) and _GATEWAY_NAME.match(gateway)):
        raise ValidationFailed("guardrail_config.enforcement.gateway: the name of a registered tool gateway")
    if not cfg or "policy" not in cfg:
        return cfg
    try:
        policy = load_policy(cfg["policy"])
    except (ValidationError, ValueError) as exc:
        details = (
            exc.errors(include_url=False, include_context=False) if isinstance(exc, ValidationError) else None
        )
        msg = brief_errors(exc) if isinstance(exc, ValidationError) else str(exc)[:500]
        raise ValidationFailed(f"invalid guardrail policy: {msg}", details) from exc
    return {
        **cfg,
        "engine": "agentrel-guardrails",
        "policy": policy.model_dump(mode="json", by_alias=True, exclude_defaults=True),
        "policy_digest": policy_digest(policy),
    }


def _check_secrets(db: Session, adapter_config: dict[str, Any]) -> None:
    """An agent's headers go to the agent's host, so whoever registers one could have another secret
    of the platform sent there: a model provider's key or an alert channel's address."""
    from agentrel_api.modules.alerts.models import AlertChannel
    from agentrel_api.modules.llm.models import ModelProvider

    def refs(value: Any) -> set[str]:
        return set(re.findall(r'"(secret:[A-Z0-9_]+)"', json.dumps(value)))

    if not (asked := refs(adapter_config)):
        return
    if allowed := get_settings().agent_secret_list:
        if wrong := sorted(asked - {f"secret:{name}" for name in allowed}):
            raise ValidationFailed(f"{', '.join(wrong)} is not in AGENTREL_AGENT_SECRETS")
        return
    taken = {*db.scalars(select(ModelProvider.api_key_ref))} | refs(
        list(db.scalars(select(AlertChannel.config)))
    )
    if wrong := sorted(asked & taken):
        raise ValidationFailed(
            f"{', '.join(wrong)} belongs to a model provider or an alert channel; "
            "give the agent a secret of its own"
        )


def create_version(db: Session, p: Principal, agent: Agent, body: AgentVersionCreate) -> AgentVersion:
    ensure_active(db, agent.id)
    try:
        parsed = parse_adapter_config(body.adapter_config)
        cfg = parsed.to_http() if isinstance(parsed, SdkAdapterConfig) else parsed
        cfg.validate_endpoints(resolve=False)  # DNS is re-checked at call time
    except ValidationError as exc:
        raise ValidationFailed(
            "invalid adapter_config", exc.errors(include_url=False, include_context=False)
        ) from exc
    except UnsafeEndpoint as exc:
        raise ValidationFailed(f"unsafe endpoint: {exc}") from exc
    except AdapterError as exc:
        raise ValidationFailed(str(exc)) from exc
    adapter_config = parsed.model_dump(mode="json")
    _check_secrets(db, adapter_config)
    try:
        check_group_limit(db, p.workspace_id, agent.id, adapter_config)
    except ValueError as exc:
        raise ValidationFailed(str(exc)) from exc
    artifact = body.artifact.model_dump() if body.artifact else {}
    if artifact and body.artifact_digest and body.artifact_digest != artifact["image_id"]:
        raise ValidationFailed("artifact_digest must equal the bound image id")
    body.guardrail_config = _guardrail_config(body.guardrail_config)
    snapshot = {
        "agent": agent.slug,
        "adapter_config": adapter_config,
        **body.model_dump(exclude={"adapter_config", "artifact_digest", "artifact", "notes", "version"}),
    }
    av = AgentVersion(
        agent_id=agent.id,
        workspace_id=p.workspace_id,
        version=body.version,
        adapter_config=adapter_config,
        agent_config=body.agent_config,
        model_identifier=body.model_identifier,
        model_parameters=body.model_parameters,
        prompt_version=body.prompt_version,
        tool_schemas=body.tool_schemas,
        contract=body.contract,
        guardrail_config=body.guardrail_config,
        capabilities=cfg.capabilities().as_dict(),
        source_commit=body.source_commit,
        artifact_digest=(artifact.get("image_id") if artifact else None)
        or body.artifact_digest
        or sha256_digest(snapshot),
        artifact=artifact,
        notes=body.notes,
        created_by=p.email,
    )
    db.add(av)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise Conflict(f"version '{body.version}' already exists for this agent") from exc
    record(
        db,
        p,
        "agent_version.create",
        "agent_version",
        av.id,
        resource_version=av.version,
        data={
            "agent_id": str(agent.id),
            "artifact_digest": av.artifact_digest,
            "artifact_reference": artifact.get("reference"),
        },
    )
    db.commit()
    return av


def summaries(db: Session, p: Principal, agents: list[Agent]) -> list[dict[str, Any]]:
    """Agents with their latest version, latest run and latest release decision, and since when it is
    stopped. Four queries for the whole list (versions, latest run per agent, latest decision per agent,
    stops)."""
    ids = [a.id for a in agents]
    by_agent: dict[Any, list[AgentVersion]] = {i: [] for i in ids}
    if ids:
        for v in db.scalars(
            select(AgentVersion)
            .where(AgentVersion.agent_id.in_(ids))
            .order_by(AgentVersion.created_at.desc())
        ):
            by_agent[v.agent_id].append(v)
    runs: dict[Any, EvaluationRun] = {}
    decisions: dict[Any, str] = {}
    stopped: dict[Any, datetime] = {}
    if ids:
        stopped = {
            agent_id: at
            for agent_id, at in db.execute(
                select(AgentStop.agent_id, AgentStop.created_at).where(
                    AgentStop.agent_id.in_(ids), AgentStop.ended_at.is_(None)
                )
            )
        }
        # Newest run of each version (one index probe each), then the newest per agent: sorting
        # every run of the agent to keep one reads the whole run history.
        version_latest = (
            select(EvaluationRun)
            .where(EvaluationRun.agent_version_id == AgentVersion.id)
            .order_by(EvaluationRun.created_at.desc())
            .limit(1)
            .correlate(AgentVersion)
            .lateral()
        )
        run_of = aliased(EvaluationRun, version_latest)
        latest_run = (
            select(AgentVersion.agent_id, run_of)
            .select_from(AgentVersion)
            .join(version_latest, true())
            .where(AgentVersion.agent_id.in_(ids))
            .ext(distinct_on(AgentVersion.agent_id))
            .order_by(AgentVersion.agent_id, run_of.created_at.desc())
        )
        runs = {agent_id: run for agent_id, run in db.execute(latest_run)}
        latest_decision = (
            select(AgentVersion.agent_id, ReleaseDecision.decision)
            .join(Release, Release.agent_version_id == AgentVersion.id)
            .join(ReleaseDecision, ReleaseDecision.release_id == Release.id)
            .where(AgentVersion.agent_id.in_(ids))
            .ext(distinct_on(AgentVersion.agent_id))
            .order_by(AgentVersion.agent_id, ReleaseDecision.created_at.desc())
        )
        decisions = {agent_id: d for agent_id, d in db.execute(latest_decision)}
    out = []
    for a in agents:
        versions = by_agent[a.id]
        run = runs.get(a.id)
        last_run = None
        if run:
            ts = (run.summary or {}).get("task_success", {})
            label = next((v.version for v in versions if v.id == run.agent_version_id), None)
            last_run = {
                "id": str(run.id),
                "agent_version": label,
                "status": run.status,
                "created_at": run.created_at,
                "pass_rate": ts.get("rate"),
                "critical_failures": (run.summary or {}).get("critical_failures"),
            }
        release_status = decisions.get(a.id)
        out.append(
            {
                **{
                    c: getattr(a, c)
                    for c in (
                        "id",
                        "slug",
                        "name",
                        "description",
                        "owner",
                        "team",
                        "domain",
                        "risk_level",
                        "agent_type",
                        "framework",
                        "integration_method",
                        "created_at",
                        "archived_at",
                    )
                },
                "latest_version": versions[0].version if versions else None,
                "latest_version_id": versions[0].id if versions else None,
                "version_count": len(versions),
                "last_run": last_run,
                "release_status": release_status,
                "stopped_at": stopped.get(a.id),
                "versions": versions,
            }
        )
    return out


def list_agents(
    db: Session, p: Principal, risk: str | None, team: str | None, archived: bool = False
) -> list[Agent]:
    q = select(Agent).where(Agent.workspace_id == p.workspace_id)
    q = q.where(Agent.archived_at.is_not(None) if archived else Agent.archived_at.is_(None))
    if risk:
        q = q.where(Agent.risk_level == risk)
    if team:
        q = q.where(Agent.team == team)
    return list(db.scalars(q.order_by(Agent.name)).all())


def count_agents(db: Session, p: Principal) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(Agent)
            .where(Agent.workspace_id == p.workspace_id, Agent.archived_at.is_(None))
        )
        or 0
    )


def health(av: AgentVersion) -> dict[str, Any]:
    adapter = build_adapter(av.adapter_config)
    if not adapter.capabilities.health:
        return {"healthy": None, "reason": "no health_check configured"}
    healthy = asyncio.run(adapter.health())
    out: dict[str, Any] = {"healthy": healthy}
    if healthy and av.adapter_config.get("type") == "sdk":
        out["capabilities"] = asyncio.run(sdk_capability_check(av.adapter_config, adapter))
    return out


async def sdk_capability_check(cfg: dict[str, Any], adapter: Any) -> dict[str, Any]:
    """Compares declared capabilities with what the SDK agent reports it implements."""
    from agentrel_api.modules.integrations.http_adapter import EndpointSpec

    url = cfg["base_url"].rstrip("/") + "/agentrel/v1/capabilities"
    try:
        reported = await adapter._call_endpoint(
            EndpointSpec(url=url, headers=cfg.get("headers", {})), "health", {}
        )
    except AdapterError as exc:
        return {"ok": False, "error": str(exc)}
    declared = cfg.get("capabilities", {})
    mismatch = {
        k: {"declared": v, "reported": (reported or {}).get(k)}
        for k, v in declared.items()
        if v and not (reported or {}).get(k)
    }
    return {"ok": not mismatch, "declared": declared, "reported": reported, "mismatch": mismatch}
