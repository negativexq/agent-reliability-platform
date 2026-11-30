from typing import Any
from uuid import UUID

from agentrel_guardrails import ExecutionContext, GuardrailEngine, SessionState, load_policy, policy_digest
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal, reader
from agentrel_api.core.db import get_db
from agentrel_api.core.errors import NotFound, ValidationFailed
from agentrel_api.core.pagination import encode_cursor, page
from agentrel_api.modules.agents.models import Agent, AgentVersion
from agentrel_api.modules.evaluations.models import EvaluationRun
from agentrel_api.modules.security import service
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
    """Newest first, paged with `cursor`. The retest status is derived from later runs, so the
    `retest` filter reads findings in batches until the page is full: it is applied before the
    limit, never after it."""
    q = select(SecurityFinding).where(SecurityFinding.workspace_id == p.workspace_id)
    if agent_id:
        q = q.where(SecurityFinding.agent_id == agent_id)
    if run_id:
        q = q.where(SecurityFinding.run_id == run_id)
    if category:
        q = q.where(SecurityFinding.category == category)
    items: list[dict] = []
    next_cursor = cursor
    while True:
        rows, next_cursor = page(db, q, SecurityFinding.created_at, SecurityFinding.id, next_cursor, limit)
        batch = service.findings_out(db, rows)
        for f, item in zip(rows, batch, strict=True):
            if retest and item["retest"]["status"] != retest:
                continue
            items.append(item)
            if len(items) == limit:
                # The page is full: continue after this finding next time.
                more = next_cursor is not None or f is not rows[-1]
                return {
                    "items": items,
                    "next_cursor": encode_cursor(f.created_at, f.id) if more else None,
                    "disclaimer": catalog()["disclaimer"],
                }
        if next_cursor is None:
            return {"items": items, "next_cursor": None, "disclaimer": catalog()["disclaimer"]}


@router.get("/evaluation-runs/{run_id}/security")
def run_security(run_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    run = db.get(EvaluationRun, run_id)
    if run is None or run.workspace_id != p.workspace_id:
        raise NotFound("evaluation run not found")
    sec = (run.summary or {}).get("security")
    if sec is None:  # running, or finalized before Phase 4
        sec = {**service.security_metrics(db, [run_id]), "coverage": service.coverage(db, run_id)}
    rows = db.scalars(select(SecurityFinding).where(SecurityFinding.run_id == run_id)).all()
    return {
        **sec,
        "findings": service.findings_out(db, rows),
        "disclaimer": catalog()["disclaimer"],
    }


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
    )  # session, tenant, authenticated, principal, facts, approval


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
            "invalid guardrail policy", exc.errors(include_url=False, include_context=False)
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
            )
        except (TypeError, ValueError) as exc:
            raise ValidationFailed(f"invalid context: {exc}") from exc
        d = engine.check_tool(body.tool, body.args, ctx, SessionState())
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
        }
        for s, av, ex in rows
    ]
    return {"items": items, "next_cursor": next_cursor}
