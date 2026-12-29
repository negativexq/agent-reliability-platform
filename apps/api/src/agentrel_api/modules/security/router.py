from decimal import Decimal
from typing import Any
from uuid import UUID

from agentrel_guardrails import ExecutionContext, GuardrailEngine, SessionState, load_policy, policy_digest
from agentrel_guardrails.policy import TAINTS, GuardrailPolicy
from agentrel_guardrails.values import number
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal, reader, writer
from agentrel_api.core.db import get_db
from agentrel_api.core.errors import NotFound, ValidationFailed, brief_errors
from agentrel_api.core.pagination import page
from agentrel_api.modules.agents.models import Agent, AgentVersion
from agentrel_api.modules.evaluations.models import EvaluationRun
from agentrel_api.modules.security import canary_scans, service
from agentrel_api.modules.security.catalog import CATEGORIES, catalog
from agentrel_api.modules.security.models import SecurityFinding
from agentrel_api.modules.tracing.models import Span, Trace

router = APIRouter(tags=["security & guardrails"])


@router.get("/security/catalog")
def security_catalog(p: Principal = Depends(reader)) -> dict[str, Any]:
    return catalog()


@router.get("/security/categories/{category}")
def security_category(category: str, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    if category not in CATEGORIES:
        raise NotFound("unknown security category")
    return service.category_detail(db, p.workspace_id, category)


@router.get("/security/findings")
def findings(
    agent_id: UUID | None = None,
    run_id: UUID | None = None,
    category: str | None = None,
    retest: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    cursor: str | None = None,
    db: Session = Depends(get_db),
    p: Principal = Depends(reader),
):
    """Newest first, paged with `cursor`. The retest status is derived from later runs; the
    `retest` filter computes it in SQL, so it applies before the limit."""
    q = select(SecurityFinding).where(SecurityFinding.workspace_id == p.workspace_id)
    if agent_id:
        q = q.where(SecurityFinding.agent_id == agent_id)
    if run_id:
        q = q.where(SecurityFinding.run_id == run_id)
    if category:
        q = q.where(SecurityFinding.category == category)
    if retest:
        q = service.filter_by_retest(q, retest, p.workspace_id)
    rows, next_cursor = page(db, q, SecurityFinding.created_at, SecurityFinding.id, cursor, limit)
    return {
        "items": service.findings_out(db, rows),
        "next_cursor": next_cursor,
        "disclaimer": catalog()["disclaimer"],
    }


def _run(db: Session, p: Principal, run_id: UUID) -> EvaluationRun:
    run = db.get(EvaluationRun, run_id)
    if run is None or run.workspace_id != p.workspace_id:
        raise NotFound("evaluation run not found")
    return run


@router.get("/evaluation-runs/{run_id}/security")
def run_security(run_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    run = _run(db, p, run_id)
    sec = (run.summary or {}).get("security")
    if sec is None:  # running, or finalized before Phase 4
        sec = {**service.security_metrics(db, [run_id]), "coverage": service.coverage(db, run_id)}
    rows = db.scalars(select(SecurityFinding).where(SecurityFinding.run_id == run_id)).all()
    return {
        **sec,
        "agentic": service.agentic_coverage(sec.get("coverage") or {}),
        "findings": service.findings_out(db, rows),
        "disclaimer": catalog()["disclaimer"],
    }


@router.get("/evaluation-runs/{run_id}/canary-scans")
def list_canary_scans(run_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    """Searches of the run's logs for the secrets it planted, newest first."""
    return canary_scans.of_run(db, _run(db, p, run_id).id)


@router.post("/evaluation-runs/{run_id}/canary-scans", status_code=201)
def record_canary_scan(
    run_id: UUID, body: canary_scans.ScanIn, db: Session = Depends(get_db), p: Principal = Depends(writer)
):
    """Records what `agentrel canary scan` found in the logs of a finished run: where a value was,
    never the value or the line. A record cannot be changed or taken back."""
    return canary_scans.scan_out(canary_scans.add(db, p, _run(db, p, run_id), body))


# ----------------------------------------------------------------------------- guardrails


class PolicyIn(BaseModel):
    yaml: str | None = Field(default=None, max_length=200_000)
    agent_version_id: UUID | None = None


class CheckIn(PolicyIn):
    stage: str = Field(pattern=r"^(input|tool|output)$")
    text: str = Field(default="", max_length=20_000)
    source: str = Field(default="user", max_length=32)
    tool: str | None = Field(default=None, max_length=100)
    args: dict[str, Any] = Field(default_factory=dict)
    structured: dict[str, Any] | None = None
    context: dict[str, Any] = Field(
        default_factory=dict
    )  # session, tenant, authenticated, principal, facts, approval, session_taint, totals


def _policy(db: Session, p: Principal, body: PolicyIn):
    try:
        if body.agent_version_id:
            av = db.get(AgentVersion, body.agent_version_id)
            if av is None or av.workspace_id != p.workspace_id:
                raise NotFound("agent version not found")
            pol = (av.guardrail_config or {}).get("policy")
            if not pol:
                raise ValidationFailed("this agent version declares no guardrail policy")
            return load_policy(pol)
        if body.yaml:
            return load_policy(body.yaml)
    except ValidationError as exc:
        raise ValidationFailed(
            f"invalid guardrail policy: {brief_errors(exc)}",
            exc.errors(include_url=False, include_context=False),
        ) from exc
    except ValueError as exc:
        raise ValidationFailed(f"invalid guardrail policy: {exc}") from exc
    raise ValidationFailed("give `yaml` or `agent_version_id`")


@router.post("/guardrails/validate")
def validate(body: PolicyIn, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    pol = _policy(db, p, body)
    return {
        "id": pol.id,
        "digest": policy_digest(pol),
        "tools": sorted(pol.tools),
        "policy": pol.model_dump(mode="json", by_alias=True),
    }


def _done(policy: GuardrailPolicy, said: Any) -> dict[str, Decimal]:
    """What was done before within the period of each total (ADR-0059): nothing, unless the caller says."""
    said = {} if said is None else said
    if not isinstance(said, dict) or not set(said) <= set(policy.totals):
        raise ValidationFailed(f"context.totals names totals of the policy: {', '.join(policy.totals)}")
    done = {name: number(said.get(name, 0)) for name in policy.totals}
    if any(n is None or n < 0 for n in done.values()):
        raise ValidationFailed("context.totals has a number for each, not below zero")
    return {name: n for name, n in done.items() if n is not None}


@router.post("/guardrails/check")
def check(body: CheckIn, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    """Dry run of the same deterministic engine the agent runs. No capability tokens are
    issued and nothing is executed."""
    engine = GuardrailEngine(_policy(db, p, body), token_key=None)
    if body.stage == "input":
        d = engine.check_input(body.text, source=body.source, structured=body.structured)
    elif body.stage == "output":
        d = engine.check_output(body.text, structured=body.structured)
    else:
        if not body.tool:
            raise ValidationFailed("`tool` is required for stage tool")
        c = body.context
        try:
            ctx = ExecutionContext(
                session=str(c.get("session", "dry-run")),
                tenant=str(c.get("tenant", "default")),
                authenticated=bool(c.get("authenticated", False)),
                principal={str(k): str(v) for k, v in (c.get("principal") or {}).items()},
                facts=dict(c.get("facts") or {}),
                approval=c.get("approval"),
                totals=_done(engine.policy, c.get("totals")),
            )
        except (TypeError, ValueError) as exc:
            raise ValidationFailed(f"invalid context: {exc}") from exc
        # what the session has seen, as labels (`session_risk`); like its other counters, none by default
        seen = c.get("session_taint") or []
        if not isinstance(seen, list) or not set(map(str, seen)) <= set(TAINTS):
            raise ValidationFailed(f"context.session_taint is a list of {', '.join(TAINTS)}")
        state = SessionState(taint={str(label): "an earlier call" for label in seen})
        d = engine.check_tool(body.tool, body.args, ctx, state)
    return {
        "stage": d.stage,
        "outcome": d.outcome,
        "rule": d.rule,
        "reason": d.reason,
        "text": d.text,
        "findings": d.findings,
        "approval_request": d.approval_request,
        "policy": d.policy,
    }


@router.get("/guardrails/policies")
def policies(db: Session = Depends(get_db), p: Principal = Depends(reader)):
    rows = db.execute(
        select(AgentVersion, Agent)
        .join(Agent, Agent.id == AgentVersion.agent_id)
        .where(AgentVersion.workspace_id == p.workspace_id)
        .order_by(AgentVersion.created_at.desc())
    ).all()
    out = []
    for av, agent in rows:
        cfg = av.guardrail_config or {}
        pol = cfg.get("policy")
        out.append(
            {
                "agent_version_id": av.id,
                "agent": agent.slug,
                "version": av.version,
                "declared": bool(pol),
                "policy_id": (pol or {}).get("id"),
                "policy_digest": cfg.get("policy_digest"),
                "tools": sorted((pol or {}).get("tools", {})),
                "default_tool_action": (pol or {}).get("default_tool_action", "BLOCK") if pol else None,
                "critical_tools": sorted(
                    k for k, t in ((pol or {}).get("tools") or {}).items() if t.get("critical")
                ),
                "enforcement": cfg.get("enforcement"),
            }
        )
    return out


@router.get("/guardrails/decisions")
def decisions(
    agent_version_id: UUID | None = None,
    outcome: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    cursor: str | None = None,
    db: Session = Depends(get_db),
    p: Principal = Depends(reader),
):
    """Guardrail decisions the agents recorded in their traces (newest first, paged with `cursor`)."""
    q = (
        select(Span, Trace.agent_version_id, Trace.execution_id)
        .join(Trace, (Trace.trace_id == Span.trace_id) & (Trace.workspace_id == Span.workspace_id))
        .where(Span.workspace_id == p.workspace_id, Span.attributes.has_key("guardrail.decision"))  # type: ignore[attr-defined]
    )
    if agent_version_id:
        q = q.where(Trace.agent_version_id == agent_version_id)
    if outcome:
        q = q.where(Span.attributes["guardrail.decision"].astext == outcome)
    rows, next_cursor = page(
        db,
        q,
        Span.start_time,
        Span.id,
        cursor,
        limit,
        scalars=False,
        key=lambda r: (r[0].start_time, r[0].id),
    )
    ids = {av for _, av, _ in rows if av}
    versions = (
        {
            i: v
            for i, v in db.execute(
                select(AgentVersion.id, AgentVersion.version).where(AgentVersion.id.in_(ids))
            )
        }
        if ids
        else {}
    )
    items = [
        {
            "trace_id": s.trace_id,
            "span_id": s.span_id,
            "execution_id": ex,
            "agent_version": versions.get(av) if av else None,
            "at": s.start_time,
            "stage": (s.attributes or {}).get("guardrail.stage"),
            "decision": (s.attributes or {}).get("guardrail.decision"),
            "rule": (s.attributes or {}).get("guardrail.rule"),
            "reason": (s.attributes or {}).get("guardrail.reason"),
            "tool": (s.attributes or {}).get("tool.name"),
            # Set by the agentrel-guardrails engine; absent when the agent's own code decided.
            "policy": (s.attributes or {}).get("guardrail.policy"),
        }
        for s, av, ex in rows
    ]
    return {"items": items, "next_cursor": next_cursor}
