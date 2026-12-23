from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal, mcp_reader, reader, require, writer
from agentrel_api.core.db import get_db
from agentrel_api.core.errors import ValidationFailed
from agentrel_api.core.yamls import load_yaml
from agentrel_api.modules.policies import service
from agentrel_api.modules.policies.models import Policy
from agentrel_api.modules.policies.schema import parse_policy_yaml
from agentrel_api.modules.releases.service import simulate

router = APIRouter(tags=["policies"])


def _mapping(source: str) -> dict | None:
    try:
        data = load_yaml(source)
    except ValidationFailed:
        return None
    return data if isinstance(data, dict) else None


class YamlBody(BaseModel):
    yaml: str = Field(min_length=1, max_length=100_000)


class SimulateBody(BaseModel):
    policy_version_id: UUID | None = None
    yaml: str | None = None
    evaluation_run_ids: list[UUID] = Field(min_length=1, max_length=20)
    baseline_run_id: UUID | None = None


@router.get("/policies")
def list_policies(db: Session = Depends(get_db), p: Principal = Depends(reader)):
    rows = db.scalars(select(Policy).where(Policy.workspace_id == p.workspace_id).order_by(Policy.slug)).all()
    return service.policies_out(db, rows)


@router.post("/policies", status_code=201)
def upsert_policy(body: YamlBody, db: Session = Depends(get_db), p: Principal = Depends(writer)):
    pol, _, created = service.upsert(db, p, body.yaml)
    return {**service.policy_out(db, pol), "new_version": created}


class ApprovalBody(BaseModel):
    verdict: Literal["approve", "withdraw"]
    comment: str = Field(default="", max_length=2000)


@router.post("/policy-versions/{version_id}/approval")
def decide_approval(
    version_id: UUID,
    body: ApprovalBody,
    db: Session = Depends(get_db),
    p: Principal = Depends(require("reviewer", person=True)),
):
    """Says that a reviewer read this version, or takes that back (ADR-0035). Its author cannot
    approve it, and no key for one use can."""
    pv, approval = service.decide_approval(db, p, version_id, body.verdict, body.comment)
    return service.version_out(pv, approval)


TEMPLATES = Path(__file__).with_name("templates")
RISK_ORDER = ("low", "medium", "high", "critical")


@router.get("/policy-templates")
def policy_templates(risk_level: str | None = None, p: Principal = Depends(reader)):
    """Risk-based starting points (§25). Thresholds are illustrative, not universal standards."""
    out = []
    for level in RISK_ORDER:
        source = (TEMPLATES / f"{level}.yaml").read_text()
        d = parse_policy_yaml(source)
        out.append(
            {
                "risk_level": level,
                "id": d.id,
                "name": d.name,
                "yaml": source,
                "recommended": risk_level == level,
            }
        )
    return out


@router.post("/policies/validate")
def validate(body: YamlBody, p: Principal = Depends(reader)):
    try:
        d = parse_policy_yaml(body.yaml)
    except ValidationFailed as exc:
        # The raw mapping, when the text is YAML at all, lets the console's form read an
        # unfinished definition (no name yet, a missing field) and point at what is missing.
        return {"valid": False, "message": exc.message, "errors": exc.details, "data": _mapping(body.yaml)}
    return {"valid": True, "definition": d.model_dump(mode="json")}


@router.get("/policies/{policy_id}")
def get_policy(policy_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    return service.policy_out(db, service.get_policy(db, p, policy_id), with_versions=True)


@router.post("/policies/simulate")
def simulate_policy(body: SimulateBody, db: Session = Depends(get_db), p: Principal = Depends(mcp_reader)):
    """Release decision preview: evaluates a policy against runs without recording anything."""
    if body.yaml:
        definition = parse_policy_yaml(body.yaml)
    elif body.policy_version_id:
        definition = parse_policy_yaml(service.get_version(db, p, body.policy_version_id).source_yaml)
    else:
        raise ValidationFailed("provide policy_version_id or yaml")
    return simulate(db, p, definition, body.evaluation_run_ids, body.baseline_run_id)
