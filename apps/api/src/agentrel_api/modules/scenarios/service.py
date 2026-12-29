from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal
from agentrel_api.core.canonical import sha256_digest
from agentrel_api.core.errors import Conflict, NotFound, ValidationFailed
from agentrel_api.modules.agents.models import Agent
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.scenarios.approvals import (
    approval_out,
    content_digest,
    note_change,
    suites_approved,
)
from agentrel_api.modules.scenarios.models import (
    Scenario,
    ScenarioVersion,
    SuiteScenario,
    TestSuite,
)
from agentrel_api.modules.scenarios.schema import parse_scenario_yaml


def get_scenario(db: Session, p: Principal, scenario_id: UUID) -> Scenario:
    sc = db.get(Scenario, scenario_id)
    if sc is None or sc.workspace_id != p.workspace_id:
        raise NotFound("scenario not found")
    return sc


def latest(db: Session, sc: Scenario) -> ScenarioVersion | None:
    return db.scalar(
        select(ScenarioVersion).where(
            ScenarioVersion.scenario_id == sc.id, ScenarioVersion.version == sc.latest_version
        )
    )


def _agent_id(db: Session, p: Principal, slug: str | None) -> UUID | None:
    if not slug:
        return None
    agent = db.scalar(select(Agent).where(Agent.workspace_id == p.workspace_id, Agent.slug == slug))
    if agent is None:
        raise ValidationFailed(f"scenario references unknown agent '{slug}'")
    return agent.id


def upsert(
    db: Session, p: Principal, source: str, *, must_exist: UUID | None = None, must_be_new: bool = False
) -> tuple[Scenario, ScenarioVersion, bool]:
    """Creates the scenario or a new immutable version when the definition changed.
    Returns (scenario, version, created_new_version)."""
    definition = parse_scenario_yaml(source)
    data = definition.model_dump(mode="json")
    # Digest over what the author specified: adding a defaulted field to the schema must not
    # turn every unchanged definition into a "new version" (ADR-0013).
    digest = sha256_digest(definition.model_dump(mode="json", exclude_defaults=True))
    sc = db.scalar(
        select(Scenario)
        .where(Scenario.workspace_id == p.workspace_id, Scenario.slug == definition.id)
        .with_for_update()
    )
    if must_exist and (sc is None or sc.id != must_exist):
        raise ValidationFailed("scenario id in YAML does not match this scenario")
    if sc is not None and must_be_new:
        raise Conflict(f"scenario '{definition.id}' already exists; create a new version")
    agent_id = _agent_id(db, p, definition.agent)
    if sc is None:
        sc = Scenario(
            workspace_id=p.workspace_id,
            slug=definition.id,
            name=definition.name,
            agent_id=agent_id,
            category=definition.category,
            severity=definition.severity,
            latest_version=0,
        )
        db.add(sc)
        try:
            db.flush()
        except IntegrityError as exc:
            db.rollback()
            raise Conflict("scenario created concurrently; retry") from exc
    else:
        cur = latest(db, sc)
        if cur and cur.digest == digest:
            db.commit()
            return sc, cur, False
    sc.latest_version += 1
    sc.name, sc.category, sc.severity, sc.agent_id = (
        definition.name,
        definition.category,
        definition.severity,
        agent_id,
    )
    sv = ScenarioVersion(
        scenario_id=sc.id,
        workspace_id=p.workspace_id,
        version=sc.latest_version,
        definition=data,
        source_yaml=source,
        digest=digest,
        created_by=p.email,
    )
    db.add(sv)
    db.flush()
    record(
        db,
        p,
        "scenario_version.create",
        "scenario",
        sc.id,
        resource_version=str(sv.version),
        data={"slug": sc.slug, "digest": digest},
    )
    db.commit()
    return sc, sv, True


def versions(db: Session, sc: Scenario) -> list[ScenarioVersion]:
    return list(
        db.scalars(
            select(ScenarioVersion)
            .where(ScenarioVersion.scenario_id == sc.id)
            .order_by(ScenarioVersion.version.desc())
        ).all()
    )


def list_scenarios(db: Session, p: Principal) -> list[dict[str, Any]]:
    rows = db.execute(
        select(Scenario, ScenarioVersion)
        .join(
            ScenarioVersion,
            (ScenarioVersion.scenario_id == Scenario.id)
            & (ScenarioVersion.version == Scenario.latest_version),
        )
        .where(Scenario.workspace_id == p.workspace_id)
        .order_by(Scenario.slug)
    ).all()
    return [scenario_out(sc, sv) for sc, sv in rows]


def scenario_out(sc: Scenario, sv: ScenarioVersion | None) -> dict[str, Any]:
    d = sv.definition if sv else {}
    return {
        "id": sc.id,
        "slug": sc.slug,
        "name": sc.name,
        "agent_id": sc.agent_id,
        "category": sc.category,
        "severity": sc.severity,
        "latest_version": sc.latest_version,
        "tags": d.get("tags", []),
        "assertion_count": len(d.get("assertions", [])),
        "step_count": len(d.get("steps", [])) + sum(len(c["steps"]) for c in d.get("conversations") or []),
        "conversation_count": len(d.get("conversations") or []),
        "start": d.get("start") or "together",
        "repeat": d.get("execution", {}).get("repeat", 1),
        "wording_count": 1 + len(d.get("rewordings") or []),
        "created_at": sc.created_at,
    }


# ------------------------------------------------------------------------------ suites


def get_suite(db: Session, p: Principal, suite_id: UUID) -> TestSuite:
    s = db.get(TestSuite, suite_id)
    if s is None or s.workspace_id != p.workspace_id:
        raise NotFound("test suite not found")
    return s


def _scenario_ids(db: Session, p: Principal, ids: list[UUID], slugs: list[str]) -> list[UUID]:
    out = list(ids)
    if slugs:
        found = dict(
            db.execute(
                select(Scenario.slug, Scenario.id).where(
                    Scenario.workspace_id == p.workspace_id, Scenario.slug.in_(slugs)
                )
            ).all()
        )
        missing = sorted(set(slugs) - set(found))
        if missing:
            raise ValidationFailed(f"unknown scenarios: {missing}")
        out += list(found.values())
    valid = set(
        db.scalars(
            select(Scenario.id).where(Scenario.workspace_id == p.workspace_id, Scenario.id.in_(out))
        ).all()
    )
    if set(out) - valid:
        raise NotFound("scenario not found")
    return sorted(set(out))


def create_suite(
    db: Session,
    p: Principal,
    slug: str,
    name: str,
    description: str,
    agent_id: UUID | None,
    ids: list[UUID],
    slugs: list[str],
) -> TestSuite:
    scenario_ids = _scenario_ids(db, p, ids, slugs)
    suite = TestSuite(
        workspace_id=p.workspace_id, slug=slug, name=name, description=description, agent_id=agent_id
    )
    db.add(suite)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise Conflict(f"suite '{slug}' already exists") from exc
    db.add_all(SuiteScenario(suite_id=suite.id, scenario_id=i) for i in scenario_ids)
    note_change(db, p, suite)
    record(
        db,
        p,
        "test_suite.create",
        "test_suite",
        suite.id,
        data={"slug": slug, "scenarios": [str(i) for i in scenario_ids]},
    )
    db.commit()
    return suite


def set_suite_scenarios(
    db: Session, p: Principal, suite: TestSuite, ids: list[UUID], slugs: list[str], *, keep: bool = False
) -> None:
    """Makes these the suite's scenarios, or with `keep` adds them to what it has."""
    scenario_ids = _scenario_ids(db, p, ids, slugs)
    # one at a time with an approval, which is for the scenarios its reviewer saw
    db.execute(select(TestSuite.id).where(TestSuite.id == suite.id).with_for_update())
    before = db.scalars(select(SuiteScenario.scenario_id).where(SuiteScenario.suite_id == suite.id)).all()
    if keep:
        scenario_ids = list(dict.fromkeys([*before, *scenario_ids]))
    if set(before) != set(scenario_ids):
        note_change(db, p, suite)
    db.execute(delete(SuiteScenario).where(SuiteScenario.suite_id == suite.id))
    db.add_all(SuiteScenario(suite_id=suite.id, scenario_id=i) for i in scenario_ids)
    record(
        db, p, "test_suite.update", "test_suite", suite.id, data={"scenarios": [str(i) for i in scenario_ids]}
    )
    db.commit()


def suite_out(db: Session, suite: TestSuite) -> dict[str, Any]:
    return suites_out(db, [suite])[0]


def suites_out(db: Session, suites: Sequence[TestSuite]) -> list[dict[str, Any]]:
    """Suites with their scenarios at the latest version, in the same queries for any number."""
    by_suite: dict[UUID, list[dict[str, Any]]] = {s.id: [] for s in suites}
    contents: dict[UUID, list[tuple[str, str]]] = {s.id: [] for s in suites}
    if suites:
        rows = db.execute(
            select(SuiteScenario.suite_id, Scenario, ScenarioVersion)
            .join(Scenario, SuiteScenario.scenario_id == Scenario.id)
            .join(
                ScenarioVersion,
                (ScenarioVersion.scenario_id == Scenario.id)
                & (ScenarioVersion.version == Scenario.latest_version),
            )
            .where(SuiteScenario.suite_id.in_(list(by_suite)))
            .order_by(Scenario.slug)
        ).all()
        for suite_id, sc, sv in rows:
            by_suite[suite_id].append(scenario_out(sc, sv))
            contents[suite_id].append((sc.slug, sv.digest))
    digests = {i: content_digest(c) for i, c in contents.items()}
    approved = suites_approved(db, digests.items())
    return [
        {
            "id": s.id,
            "slug": s.slug,
            "name": s.name,
            "description": s.description,
            "agent_id": s.agent_id,
            "created_at": s.created_at,
            "scenarios": by_suite[s.id],
            "digest": digests[s.id],
            "approval": approval_out(approved.get((s.id, digests[s.id]))),
        }
        for s in suites
    ]


def count_suite_scenarios(db: Session, suite_id: UUID) -> int:
    return (
        db.scalar(select(func.count()).select_from(SuiteScenario).where(SuiteScenario.suite_id == suite_id))
        or 0
    )
