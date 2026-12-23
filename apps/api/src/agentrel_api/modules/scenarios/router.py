from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal, mcp_reader, mcp_writer, reader, require, writer
from agentrel_api.core.db import get_db
from agentrel_api.core.errors import ValidationFailed
from agentrel_api.core.yamls import load_yaml
from agentrel_api.modules.evaluations.evaluators.registry import describe
from agentrel_api.modules.scenarios import approvals, service
from agentrel_api.modules.scenarios.models import TestSuite
from agentrel_api.modules.scenarios.schema import parse_scenario_yaml

router = APIRouter(tags=["scenarios"])


def _mapping(source: str) -> dict | None:
    try:
        data = load_yaml(source)
    except ValidationFailed:
        return None
    return data if isinstance(data, dict) else None


class YamlBody(BaseModel):
    yaml: str = Field(min_length=1, max_length=200_000)


class SuiteCreate(BaseModel):
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9\-]{1,63}$")
    name: str
    description: str = ""
    agent_id: UUID | None = None
    scenario_ids: list[UUID] = Field(default_factory=list)
    scenario_slugs: list[str] = Field(default_factory=list)


class SuiteScenarios(BaseModel):
    scenario_ids: list[UUID] = Field(default_factory=list)
    scenario_slugs: list[str] = Field(default_factory=list)


class VersionOut(BaseModel):
    id: UUID
    version: int
    digest: str
    definition: dict[str, Any]
    source_yaml: str
    created_by: str
    created_at: datetime


@router.get("/evaluators")
def evaluators(p: Principal = Depends(reader)):
    return describe()


@router.post("/scenarios/validate")
def validate(body: YamlBody, p: Principal = Depends(mcp_reader)):
    try:
        d = parse_scenario_yaml(body.yaml)
    except ValidationFailed as exc:
        # The raw mapping, when the text is YAML at all, lets the console's form read an
        # unfinished definition (no name yet, a missing field) and point at what is missing.
        return {"valid": False, "message": exc.message, "errors": exc.details, "data": _mapping(body.yaml)}
    return {"valid": True, "definition": d.model_dump(mode="json")}


@router.get("/scenarios")
def list_scenarios(db: Session = Depends(get_db), p: Principal = Depends(reader)):
    return service.list_scenarios(db, p)


@router.post("/scenarios", status_code=201)
def create_scenario(body: YamlBody, db: Session = Depends(get_db), p: Principal = Depends(writer)):
    sc, sv, _ = service.upsert(db, p, body.yaml, must_be_new=True)
    return service.scenario_out(sc, sv)


@router.put("/scenarios")
def upsert_scenario(body: YamlBody, db: Session = Depends(get_db), p: Principal = Depends(mcp_writer)):
    sc, sv, created = service.upsert(db, p, body.yaml)
    return {**service.scenario_out(sc, sv), "new_version": created}


@router.get("/scenarios/{scenario_id}")
def get_scenario(scenario_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    sc = service.get_scenario(db, p, scenario_id)
    vs = service.versions(db, sc)
    return {
        **service.scenario_out(sc, vs[0] if vs else None),
        "versions": [VersionOut.model_validate(v, from_attributes=True) for v in vs],
    }


@router.post("/scenarios/{scenario_id}/versions", status_code=201)
def new_version(
    scenario_id: UUID, body: YamlBody, db: Session = Depends(get_db), p: Principal = Depends(writer)
):
    service.get_scenario(db, p, scenario_id)
    sc, sv, created = service.upsert(db, p, body.yaml, must_exist=scenario_id)
    return {**service.scenario_out(sc, sv), "new_version": created}


@router.get("/test-suites")
def list_suites(db: Session = Depends(get_db), p: Principal = Depends(reader)):
    suites = db.scalars(
        select(TestSuite).where(TestSuite.workspace_id == p.workspace_id).order_by(TestSuite.name)
    ).all()
    return service.suites_out(db, suites)


@router.post("/test-suites", status_code=201)
def create_suite(body: SuiteCreate, db: Session = Depends(get_db), p: Principal = Depends(mcp_writer)):
    s = service.create_suite(
        db, p, body.slug, body.name, body.description, body.agent_id, body.scenario_ids, body.scenario_slugs
    )
    return service.suite_out(db, s)


@router.get("/test-suites/{suite_id}")
def get_suite(suite_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    return service.suite_out(db, service.get_suite(db, p, suite_id))


@router.post("/test-suites/{suite_id}/scenarios")
def add_scenarios(
    suite_id: UUID, body: SuiteScenarios, db: Session = Depends(get_db), p: Principal = Depends(mcp_writer)
):
    """Adds to what the suite runs. An MCP key may do this and not the PUT, which can also take
    scenarios out: a suite must not get weaker because an agent was talked into it."""
    suite = service.get_suite(db, p, suite_id)
    service.set_suite_scenarios(db, p, suite, body.scenario_ids, body.scenario_slugs, keep=True)
    return service.suite_out(db, suite)


@router.put("/test-suites/{suite_id}/scenarios")
def set_scenarios(
    suite_id: UUID, body: SuiteScenarios, db: Session = Depends(get_db), p: Principal = Depends(writer)
):
    suite = service.get_suite(db, p, suite_id)
    service.set_suite_scenarios(db, p, suite, body.scenario_ids, body.scenario_slugs)
    return service.suite_out(db, suite)


class SuiteApprovalBody(BaseModel):
    verdict: Literal["approve", "withdraw"]
    digest: str = Field(min_length=1, max_length=80)  # of the content that was read
    comment: str = Field(default="", max_length=2000)


@router.get("/test-suites/{suite_id}/approval")
def suite_approval(suite_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    """Whether somebody read what the suite runs now, and what is new since it was last read."""
    return approvals.suite_state(db, service.get_suite(db, p, suite_id))


@router.post("/test-suites/{suite_id}/approval")
def decide_suite_approval(
    suite_id: UUID,
    body: SuiteApprovalBody,
    db: Session = Depends(get_db),
    p: Principal = Depends(require("reviewer", person=True)),
):
    """Says that a reviewer read what this suite runs, or takes that back (ADR-0036). Whoever wrote or
    chose something that is new in it cannot approve it, and no key for one use can."""
    suite = service.get_suite(db, p, suite_id)
    return approvals.decide_suite(db, p, suite, body.verdict, body.digest, body.comment)
