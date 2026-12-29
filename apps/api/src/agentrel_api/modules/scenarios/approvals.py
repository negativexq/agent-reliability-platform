"""Whether a reviewer has read the tests a release was decided on (ADR-0036).

A policy version is approved as a text. Tests are approved as a content: of a suite, which scenarios it
runs and the exact version of each; of a dataset or an LLM judge, one version. The digest of that content is
what a run is compared with, so a scenario that is edited, added or taken out needs a new approval by itself.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, tuple_
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal
from agentrel_api.core.canonical import sha256_digest
from agentrel_api.core.errors import Conflict, Forbidden, NotFound
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.datasets.models import Dataset, DatasetItem, DatasetVersion
from agentrel_api.modules.datasets.schemas import DatasetItemIn
from agentrel_api.modules.judges.models import Judge, JudgeVersion
from agentrel_api.modules.scenarios.models import (
    Scenario,
    ScenarioVersion,
    SuiteScenario,
    TestApproval,
    TestSuite,
)

SHOWN = 50  # changed tests whose text is sent to the reader; the totals always count all


@dataclass(frozen=True)
class Test:
    __test__ = False  # not a pytest class
    key: str  # scenario slug, or an item's external id
    digest: str
    id: str  # the scenario's
    version: int


def content_digest(tests: Iterable[tuple[str, str]]) -> str:
    return sha256_digest({"scenarios": sorted([k, d] for k, d in tests)})


def suite_tests(db: Session, suite_id: UUID) -> list[Test]:
    """What the suite would run now: its scenarios, each at its latest version."""
    rows = db.execute(
        select(Scenario, ScenarioVersion)
        .join(SuiteScenario, SuiteScenario.scenario_id == Scenario.id)
        .join(
            ScenarioVersion,
            (ScenarioVersion.scenario_id == Scenario.id)
            & (ScenarioVersion.version == Scenario.latest_version),
        )
        .where(SuiteScenario.suite_id == suite_id)
        .order_by(Scenario.slug)
    ).all()
    return [Test(sc.slug, sv.digest, str(sc.id), sv.version) for sc, sv in rows]


# ------------------------------------------------------------------------------ what counts


def suites_approved(
    db: Session, contents: Iterable[tuple[UUID, str]]
) -> dict[tuple[UUID, str], TestApproval]:
    """The approval that counts for each (suite, digest of its content)."""
    pairs = list(contents)
    if not pairs:
        return {}
    last = db.scalars(
        select(TestApproval)
        .where(
            tuple_(TestApproval.suite_id, TestApproval.digest).in_(pairs),
            TestApproval.verdict != "change",
        )
        .ext(distinct_on(TestApproval.suite_id, TestApproval.digest))
        .order_by(TestApproval.suite_id, TestApproval.digest, TestApproval.seq.desc())
    )
    return {(a.suite_id, a.digest): a for a in last if a.suite_id and a.verdict == "approve"}


def datasets_approved(db: Session, version_ids: Sequence[UUID]) -> dict[UUID, TestApproval]:
    if not version_ids:
        return {}
    last = db.scalars(
        select(TestApproval)
        .where(TestApproval.dataset_version_id.in_(version_ids))
        .ext(distinct_on(TestApproval.dataset_version_id))
        .order_by(TestApproval.dataset_version_id, TestApproval.seq.desc())
    )
    return {a.dataset_version_id: a for a in last if a.dataset_version_id and a.verdict == "approve"}


def judges_approved(db: Session, version_ids: Sequence[UUID]) -> dict[UUID, TestApproval]:
    if not version_ids:
        return {}
    last = db.scalars(
        select(TestApproval)
        .where(TestApproval.judge_version_id.in_(version_ids))
        .ext(distinct_on(TestApproval.judge_version_id))
        .order_by(TestApproval.judge_version_id, TestApproval.seq.desc())
    )
    return {a.judge_version_id: a for a in last if a.judge_version_id and a.verdict == "approve"}


def approval_out(a: TestApproval | None) -> dict[str, Any] | None:
    return None if a is None else {"reviewer": a.actor, "at": a.created_at, "comment": a.comment}


def note_change(db: Session, p: Principal, suite: TestSuite) -> None:
    """Who chose the suite's scenarios: that person cannot approve the choice."""
    db.add(
        TestApproval(
            suite_id=suite.id,
            workspace_id=p.workspace_id,
            verdict="change",
            digest="",
            content=[],
            actor=p.email,
        )
    )


# ------------------------------------------------------------------------------ one suite


def _suite_base(db: Session, suite_id: UUID) -> TestApproval | None:
    """The newest approval that still counts: what the suite looked like when somebody last read it."""
    rows = db.scalars(
        select(TestApproval)
        .where(TestApproval.suite_id == suite_id, TestApproval.verdict != "change")
        .ext(distinct_on(TestApproval.digest))
        .order_by(TestApproval.digest, TestApproval.seq.desc())
    )
    return max((r for r in rows if r.verdict == "approve"), key=lambda r: r.seq, default=None)


def _suite_authors(db: Session, suite_id: UUID, tests: list[Test], base: TestApproval | None) -> list[str]:
    """Everyone who wrote something nobody has read yet: a scenario's text, or the choice of them."""
    read = {t["key"]: t for t in base.content} if base else {}
    new = [t for t in tests if t.digest != read.get(t.key, {}).get("digest")]
    # every version since the one that was read, not only the last: it was built on them
    wrote = db.execute(
        select(Scenario.slug, ScenarioVersion.version, ScenarioVersion.created_by)
        .join(Scenario, Scenario.id == ScenarioVersion.scenario_id)
        .where(ScenarioVersion.scenario_id.in_([UUID(t.id) for t in new]))
    )
    chose = db.scalars(
        select(TestApproval.actor).where(
            TestApproval.suite_id == suite_id,
            TestApproval.verdict == "change",
            TestApproval.seq > (base.seq if base else 0),
        )
    )
    return sorted({by for k, v, by in wrote if v > read.get(k, {}).get("version", 0)} | set(chose))


def suite_state(db: Session, suite: TestSuite) -> dict[str, Any]:
    tests = suite_tests(db, suite.id)
    digest = content_digest((t.key, t.digest) for t in tests)
    base = _suite_base(db, suite.id)
    before = {t["key"]: t for t in base.content} if base else {}
    now = {t.key: t for t in tests}
    changed = [k for k in sorted(now.keys() & before.keys()) if now[k].digest != before[k]["digest"]]
    texts: dict[tuple[str, int], Any] = {}
    if changed:
        ids = [UUID(now[k].id) for k in changed[:SHOWN]]
        rows = db.execute(
            select(Scenario.slug, ScenarioVersion.version, ScenarioVersion.definition)
            .join(Scenario, Scenario.id == ScenarioVersion.scenario_id)
            .where(
                tuple_(ScenarioVersion.scenario_id, ScenarioVersion.version).in_(
                    [
                        (i, v)
                        for i, k in zip(ids, changed, strict=False)
                        for v in (now[k].version, before[k]["version"])
                    ]
                )
            )
        )
        texts = {(slug, version): definition for slug, version, definition in rows}
    return {
        "kind": "suite",
        "id": suite.id,
        "slug": suite.slug,
        "digest": digest,
        "count": len(tests),
        "approval": approval_out(suites_approved(db, [(suite.id, digest)]).get((suite.id, digest))),
        "authors": _suite_authors(db, suite.id, tests, base),
        "base": {**(approval_out(base) or {}), "digest": base.digest} if base else None,
        "changes": {
            "added": [{"key": k, "id": now[k].id} for k in sorted(now.keys() - before.keys())],
            "removed": [{"key": k} for k in sorted(before.keys() - now.keys())],
            "changed": [
                {
                    "key": k,
                    "id": now[k].id,
                    "from": before[k]["version"],
                    "to": now[k].version,
                    "before": texts.get((k, before[k]["version"])),
                    "after": texts.get((k, now[k].version)),
                }
                for k in changed
            ],
        },
    }


def decide_suite(
    db: Session, p: Principal, suite: TestSuite, verdict: str, digest: str, comment: str
) -> dict[str, Any]:
    # one at a time with whoever changes the suite: the digest is of what the reviewer saw
    db.execute(select(TestSuite.id).where(TestSuite.id == suite.id).with_for_update())
    tests = suite_tests(db, suite.id)
    # an approval of what the suite was before can be taken back too: releases still rest on it
    if verdict == "approve" and digest != content_digest((t.key, t.digest) for t in tests):
        raise Conflict("the suite changed since you opened it: read it again")
    if verdict == "approve" and not tests:
        raise Conflict("the suite has no scenarios to approve")
    _decide(
        db,
        p,
        verdict,
        approved=suites_approved(db, [(suite.id, digest)]).get((suite.id, digest)),
        authors=_suite_authors(db, suite.id, tests, _suite_base(db, suite.id)),
        what=f"suite {suite.slug}",
    )
    db.add(
        TestApproval(
            suite_id=suite.id,
            workspace_id=p.workspace_id,
            verdict=verdict,
            digest=digest,
            content=[{"key": t.key, "version": t.version, "digest": t.digest} for t in tests]
            if verdict == "approve"
            else [],
            actor=p.email,
            comment=comment,
        )
    )
    record(
        db,
        p,
        f"test_suite.{verdict}",
        "test_suite",
        suite.id,
        data={"slug": suite.slug, "digest": digest, "comment": comment},
    )
    db.commit()
    return suite_state(db, suite)


def _decide(
    db: Session, p: Principal, verdict: str, *, approved: TestApproval | None, authors: list[str], what: str
) -> None:
    if verdict == "approve":
        if p.email in authors:
            raise Forbidden(
                f"separation of duties: you wrote some of what is new in {what}; somebody else has to read it"
            )
        if approved is not None:
            raise Conflict(f"{what} is already approved by {approved.actor}")
    elif approved is None:
        raise Conflict(f"{what} is not approved")


# ------------------------------------------------------------------------------ one dataset version


def _dataset(db: Session, dv: DatasetVersion) -> Dataset:
    ds = db.get(Dataset, dv.dataset_id)
    if ds is None:
        raise NotFound("dataset not found")
    return ds


def _dataset_before(db: Session, dv: DatasetVersion) -> tuple[DatasetVersion | None, list[str]]:
    """The newest approved version before this one, and who wrote this one and those in between: a
    version starts from the one before it."""
    older = db.scalars(
        select(DatasetVersion)
        .where(DatasetVersion.dataset_id == dv.dataset_id, DatasetVersion.version <= dv.version)
        .order_by(DatasetVersion.version.desc())
    ).all()
    approved = datasets_approved(db, [v.id for v in older if v.id != dv.id])
    authors: set[str] = set()
    for v in older:
        if v.id in approved:
            return v, sorted(authors)
        authors.add(v.created_by)
    return None, sorted(authors)


def _items(db: Session, version_id: UUID) -> dict[str, dict[str, Any]]:
    rows = db.scalars(select(DatasetItem).where(DatasetItem.dataset_version_id == version_id))
    return {
        i.external_id: DatasetItemIn.model_validate(i, from_attributes=True).model_dump(mode="json")
        for i in rows
    }


def dataset_state(db: Session, dv: DatasetVersion) -> dict[str, Any]:
    base, authors = _dataset_before(db, dv)
    before = _items(db, base.id) if base else {}
    now = _items(db, dv.id)
    changed = [k for k in sorted(now.keys() & before.keys()) if now[k] != before[k]]
    base_approval = datasets_approved(db, [base.id]).get(base.id) if base else None
    return {
        "kind": "dataset",
        "id": dv.id,
        "slug": _dataset(db, dv).slug,
        "version": dv.version,
        "digest": dv.content_digest,
        "count": dv.item_count,
        "approval": approval_out(datasets_approved(db, [dv.id]).get(dv.id)),
        "authors": authors,
        "base": {**(approval_out(base_approval) or {}), "version": base.version} if base else None,
        "changes": {
            "added": [{"key": k} for k in sorted(now.keys() - before.keys())],
            "removed": [{"key": k} for k in sorted(before.keys() - now.keys())],
            "changed": [
                {
                    "key": k,
                    "before": before[k] if n < SHOWN else None,
                    "after": now[k] if n < SHOWN else None,
                }
                for n, k in enumerate(changed)
            ],
        },
    }


def decide_dataset(
    db: Session, p: Principal, dv: DatasetVersion, verdict: str, comment: str
) -> dict[str, Any]:
    db.execute(select(DatasetVersion.id).where(DatasetVersion.id == dv.id).with_for_update())
    ds = _dataset(db, dv)
    _decide(
        db,
        p,
        verdict,
        approved=datasets_approved(db, [dv.id]).get(dv.id),
        authors=_dataset_before(db, dv)[1],
        what=f"dataset {ds.slug} v{dv.version}",
    )
    db.add(
        TestApproval(
            dataset_version_id=dv.id,
            workspace_id=p.workspace_id,
            verdict=verdict,
            digest=dv.content_digest,
            content=[],
            actor=p.email,
            comment=comment,
        )
    )
    record(
        db,
        p,
        f"dataset_version.{verdict}",
        "dataset",
        ds.id,
        resource_version=str(dv.version),
        data={"slug": ds.slug, "digest": dv.content_digest, "comment": comment},
    )
    db.commit()
    return dataset_state(db, dv)


# ------------------------------------------------------------------------------ one judge version


def _judge(db: Session, jv: JudgeVersion) -> Judge:
    judge = db.get(Judge, jv.judge_id)
    if judge is None:
        raise NotFound("judge not found")
    return judge


def _judge_before(db: Session, jv: JudgeVersion) -> tuple[JudgeVersion | None, list[str]]:
    """As `_dataset_before`: the newest approved version before this one, and who wrote what came since."""
    older = db.scalars(
        select(JudgeVersion)
        .where(JudgeVersion.judge_id == jv.judge_id, JudgeVersion.version <= jv.version)
        .order_by(JudgeVersion.version.desc())
    ).all()
    approved = judges_approved(db, [v.id for v in older if v.id != jv.id])
    authors: set[str] = set()
    for v in older:
        if v.id in approved:
            return v, sorted(authors)
        authors.add(v.created_by)
    return None, sorted(authors)


def judge_state(db: Session, jv: JudgeVersion) -> dict[str, Any]:
    base, authors = _judge_before(db, jv)
    slug = _judge(db, jv).slug
    base_approval = judges_approved(db, [base.id]).get(base.id) if base else None
    changed = base is not None and base.digest != jv.digest
    return {
        "kind": "judge",
        "id": jv.id,
        "slug": slug,
        "version": jv.version,
        "digest": jv.digest,
        "count": 1,
        "approval": approval_out(judges_approved(db, [jv.id]).get(jv.id)),
        "authors": authors,
        "base": {**(approval_out(base_approval) or {}), "version": base.version} if base else None,
        "changes": {
            "added": [],
            "removed": [],
            "changed": [{"key": slug, "before": base.definition, "after": jv.definition}]
            if base is not None and changed
            else [],
        },
    }


def decide_judge(db: Session, p: Principal, jv: JudgeVersion, verdict: str, comment: str) -> dict[str, Any]:
    db.execute(select(JudgeVersion.id).where(JudgeVersion.id == jv.id).with_for_update())
    judge = _judge(db, jv)
    _decide(
        db,
        p,
        verdict,
        approved=judges_approved(db, [jv.id]).get(jv.id),
        authors=_judge_before(db, jv)[1],
        what=f"judge {judge.slug} v{jv.version}",
    )
    db.add(
        TestApproval(
            judge_version_id=jv.id,
            workspace_id=p.workspace_id,
            verdict=verdict,
            digest=jv.digest,
            content=[],
            actor=p.email,
            comment=comment,
        )
    )
    record(
        db,
        p,
        f"judge_version.{verdict}",
        "judge_version",
        jv.id,
        resource_version=str(jv.version),
        data={"judge": judge.slug, "digest": jv.digest, "comment": comment},
    )
    db.commit()
    return judge_state(db, jv)


# ------------------------------------------------------------------------------ a release's tests


def release_tests(db: Session, evidence: dict[str, Any]) -> list[dict[str, Any]]:
    """What a decision was made on, from its evidence: the tests of each run and the judges that graded
    them, each with the approval it has now."""
    runs = evidence.get("evaluation_runs") or []
    return [*run_tests(db, runs), *judge_tests(db, evidence.get("metrics") or {})]


def judge_tests(db: Session, metrics: dict[str, Any]) -> list[dict[str, Any]]:
    """The judge versions whose verdicts are in the results."""
    used = metrics.get("judges_used") or {}
    if not used:
        if any((r or {}).get("n") for r in (metrics.get("semantic") or {}).values()):
            problem = "the results do not say which judge gave their verdicts: run the tests again"
            return [_judge_entry(None, "an LLM judge", None, problem)]
        return []
    ids = [UUID(v) for v in used]
    found = {
        v.id: (v, slug)
        for v, slug in db.execute(
            select(JudgeVersion, Judge.slug)
            .join(Judge, Judge.id == JudgeVersion.judge_id)
            .where(JudgeVersion.id.in_(ids))
        )
    }
    approved = judges_approved(db, ids)
    out = []
    for vid in ids:
        jv, slug = found.get(vid, (None, "a judge"))
        name = f"judge {slug} v{jv.version}" if jv else slug
        out.append(_judge_entry(str(jv.judge_id) if jv else None, name, approved.get(vid), None, str(vid)))
    return out


def _judge_entry(
    judge_id: str | None,
    name: str,
    a: TestApproval | None,
    problem: str | None,
    version_id: str | None = None,
) -> dict[str, Any]:
    return {
        "run_id": None,
        "kind": "judge",
        "id": judge_id,
        "version_id": version_id,
        "name": name,
        "approval": approval_out(a),
        "problem": problem,
    }


def run_tests(db: Session, runs: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """What the runs of a decision tested, from its evidence, each with the approval it has now.
    `problem` says why something cannot count as approved whoever read it."""
    # two runs of one suite may have run two contents of it: each is asked for by itself
    approved = suites_approved(
        db,
        {(UUID(r["suite_id"]), r["suite"]["digest"]) for r in runs if r.get("suite_id") and r.get("suite")},
    )
    sids = {UUID(r["suite_id"]) for r in runs if r.get("suite_id")}
    slugs = {i: s for i, s in db.execute(select(TestSuite.id, TestSuite.slug).where(TestSuite.id.in_(sids)))}
    dv_ids = [UUID(r["dataset_version"]["id"]) for r in runs if r.get("dataset_version")]
    datasets = {
        v.id: (v, slug)
        for v, slug in db.execute(
            select(DatasetVersion, Dataset.slug)
            .join(Dataset, Dataset.id == DatasetVersion.dataset_id)
            .where(DatasetVersion.id.in_(dv_ids))
        )
    }
    dv_approved = datasets_approved(db, dv_ids)
    out: list[dict[str, Any]] = []
    for r in runs:
        problem = None
        if "suite" not in r:
            problem = "the decision was made before tests could be approved: evaluate the release again"
        elif r.get("faults"):
            problem = "the run added faults of its own, which are in no scenario anybody read"
        elif n := (r.get("suite") or {}).get("repeated_less"):
            problem = f"the run repeated {n} of its scenarios fewer times than they say"
        if r.get("suite_id"):
            sid, digest = UUID(r["suite_id"]), (r.get("suite") or {}).get("digest")
            a = approved.get((sid, digest)) if digest else None
            out.append(
                {
                    "run_id": r["id"],
                    "kind": "suite",
                    "id": str(sid),
                    "name": slugs.get(sid, "a suite"),
                    "approval": approval_out(a),
                    "problem": problem,
                }
            )
        if r.get("dataset_version"):
            did = UUID(r["dataset_version"]["id"])
            found = datasets.get(did)
            a = dv_approved.get(did)
            if a is not None and a.digest != r["dataset_version"]["digest"]:
                a = None
            out.append(
                {
                    "run_id": r["id"],
                    "kind": "dataset",
                    "id": str(found[0].dataset_id) if found else None,
                    "name": f"{found[1]} v{found[0].version}" if found else "a dataset",
                    "approval": approval_out(a),
                    "problem": problem,
                }
            )
    return out


def run_suite(db: Session, run_id: UUID) -> dict[str, Any] | None:
    """The scenarios a run really ran, as the content an approval is compared with."""
    from agentrel_api.modules.evaluations.models import ScenarioExecution

    rows = db.execute(
        select(Scenario.slug, ScenarioVersion.digest)
        .join(Scenario, Scenario.id == ScenarioVersion.scenario_id)
        .where(
            ScenarioVersion.id.in_(
                select(ScenarioExecution.scenario_version_id)
                .where(ScenarioExecution.run_id == run_id, ScenarioExecution.scenario_version_id.is_not(None))
                .distinct()
            )
        )
    ).all()
    if not rows:
        return None
    asked = ScenarioExecution.case_snapshot["execution"]["repeat"].as_integer()
    wording = ScenarioExecution.case_snapshot["wording"].astext
    # each wording is asked to be tried that often
    ran = (
        select(ScenarioExecution.case_key)
        .distinct()
        .where(ScenarioExecution.run_id == run_id, ScenarioExecution.scenario_version_id.is_not(None))
        .group_by(ScenarioExecution.case_key, wording)
        .having(func.count() < func.coalesce(func.max(asked), 1))
    )
    less = db.scalar(select(func.count()).select_from(ran.subquery())) or 0
    out: dict[str, Any] = {"digest": content_digest(rows), "scenarios": len(rows)}  # type: ignore[arg-type]
    return {**out, "repeated_less": less} if less else out
