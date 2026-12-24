"""Environments, deployments, promotion and rollback (§28, ADR-0016).

The API decides *whether* an artifact may run in an environment (deterministic checks against
the release decision for the exact artifact, promotion order and artifact binding). Only the
worker talks to a deployment adapter. Every transition is checked against the lifecycle and
recorded in deployment_events and the audit log.
"""

import logging
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from agentrel_api.core.auth import ROLE_RANK, Principal
from agentrel_api.core.config import get_settings
from agentrel_api.core.db import session_scope, utcnow
from agentrel_api.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from agentrel_api.modules.agents.models import Agent, AgentVersion
from agentrel_api.modules.agents.service import ensure_active
from agentrel_api.modules.alerts import service as alerts
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.deployments.adapters import get_adapter
from agentrel_api.modules.deployments.adapters.base import DeployError, DeployRequest
from agentrel_api.modules.deployments.lifecycle import IN_PROGRESS, SERVING, check_transition
from agentrel_api.modules.deployments.models import Deployment, DeploymentEvent, Environment
from agentrel_api.modules.deployments.targets import (
    TargetConfigError,
    behavior_digest,
    behavior_of,
    config_ref,
    get_target,
    load_targets,
    snapshot,
    target_from_snapshot,
)
from agentrel_api.modules.evaluations.models import EvaluationRun
from agentrel_api.modules.policies.models import Policy, PolicyVersion
from agentrel_api.modules.policies.service import approvals_of
from agentrel_api.modules.releases.attestation import behavior_evaluated
from agentrel_api.modules.releases.models import Release, ReleaseDecision
from agentrel_api.modules.releases.withdrawals import last_withdrawals
from agentrel_api.modules.scenarios.approvals import release_tests
from agentrel_api.workers import queue
from agentrel_api.workers.queue import ClaimedJob

log = logging.getLogger(__name__)

SYSTEM = "system"


# what a gated environment can ask a reviewer to have read (ADR-0035, ADR-0036)
REQUIREMENTS = ("require_approved_policy", "require_approved_tests")


# ----------------------------------------------------------------------------- helpers


def _transition(
    db: Session, dep: Deployment, new: str, actor: str, reason: str = "", data: dict[str, Any] | None = None
) -> None:
    check_transition(dep.status, new)
    db.add(
        DeploymentEvent(
            deployment_id=dep.id,
            workspace_id=dep.workspace_id,
            from_status=dep.status,
            to_status=new,
            actor=actor,
            reason=reason[:2000],
            data=data or {},
        )
    )
    dep.status, dep.updated_at = new, utcnow()


def _audit(db: Session, p: Principal | None, action: str, dep: Deployment, **data: Any) -> None:
    record(
        db,
        p,
        f"deployment.{action}",
        "deployment",
        dep.id,
        workspace_id=dep.workspace_id,
        data={"artifact_digest": dep.artifact_digest, "status": dep.status, **data},
    )


def get_environment(db: Session, p: Principal, ref: str | UUID) -> Environment:
    q = select(Environment).where(Environment.workspace_id == p.workspace_id)
    try:
        q = q.where(Environment.id == UUID(str(ref)))
    except ValueError:
        q = q.where(Environment.slug == str(ref))
    env = db.scalars(q).first()
    if env is None:
        raise NotFound("environment not found")
    return env


def get_deployment(db: Session, p: Principal, dep_id: UUID) -> Deployment:
    dep = db.get(Deployment, dep_id)
    if dep is None or dep.workspace_id != p.workspace_id:
        raise NotFound("deployment not found")
    return dep


def active_deployment(db: Session, env_id: UUID) -> Deployment | None:
    return db.scalars(
        select(Deployment).where(Deployment.environment_id == env_id, Deployment.active)
    ).first()


def _require_role(p: Principal, env: Environment) -> None:
    if ROLE_RANK[p.role] < ROLE_RANK[env.required_role]:
        raise Forbidden(f"deploying to '{env.slug}' requires role '{env.required_role}' or higher")


def _lock_env(db: Session, env: Environment) -> None:
    db.execute(select(Environment.id).where(Environment.id == env.id).with_for_update())
    busy = db.scalars(
        select(Deployment).where(Deployment.environment_id == env.id, Deployment.status.in_(IN_PROGRESS))
    ).first()
    if busy is not None:
        raise Conflict(f"environment '{env.slug}' has a deployment in progress ({busy.id}, {busy.status})")


def latest_decision(db: Session, release_id: UUID) -> ReleaseDecision | None:
    return db.scalars(
        select(ReleaseDecision)
        .where(ReleaseDecision.release_id == release_id)
        .order_by(ReleaseDecision.created_at.desc())
        .limit(1)
    ).first()


# ----------------------------------------------------------------------------- environments


def create_environment(db: Session, p: Principal, body: dict[str, Any]) -> Environment:
    try:
        get_target(body["target"])
    except TargetConfigError as exc:
        raise ValidationFailed(str(exc)) from exc
    exists = db.scalars(
        select(Environment).where(
            Environment.workspace_id == p.workspace_id, Environment.slug == body["slug"]
        )
    ).first()
    if exists:
        raise Conflict(f"environment '{body['slug']}' already exists")
    promote_from = None
    if body.get("promote_from"):
        promote_from = get_environment(db, p, body["promote_from"])
    env = Environment(
        workspace_id=p.workspace_id,
        slug=body["slug"],
        name=body.get("name") or body["slug"],
        kind=body["kind"],
        description=body.get("description", ""),
        target=body["target"],
        gate=body.get("gate", "release"),
        promote_from_id=promote_from.id if promote_from else None,
        required_role=body.get("required_role", "engineer"),
        auto_rollback=body.get("auto_rollback", True),
        rollback_after_minutes=body.get("rollback_after_minutes", 0),
        position=body.get("position", 0),
        created_by=p.email,
    )
    if env.kind in ("staging", "production", "onprem") and env.gate != "release":
        raise ValidationFailed(f"a {env.kind} environment must be gated by a release decision")
    for name in REQUIREMENTS:
        asked = body.get(name)
        setattr(env, name, env.kind in ("production", "onprem") if asked is None else asked)
    _approval_needs_a_gate(env)
    db.add(env)
    db.flush()
    record(
        db,
        p,
        "environment.create",
        "environment",
        env.id,
        data={
            **{k: v for k, v in body.items() if k != "description"},
            **{name: getattr(env, name) for name in REQUIREMENTS},
        },
    )
    db.commit()
    return env


def _approval_needs_a_gate(env: Environment) -> None:
    if env.gate != "release" and any(getattr(env, name) for name in REQUIREMENTS):
        raise ValidationFailed("an environment without a release gate has no policy or tests to approve")


def update_environment(db: Session, p: Principal, ref: str, wanted: dict[str, Any]) -> Environment:
    """What a reviewer must have read before a release may go there, and when it rolls back by itself."""
    env = get_environment(db, p, ref)
    db.refresh(env, with_for_update=True)
    before = {name: getattr(env, name) for name in wanted if getattr(env, name) != wanted[name]}
    if not before:
        return env
    for name in before:
        setattr(env, name, wanted[name])
    _approval_needs_a_gate(env)
    env.updated_at = utcnow()
    record(
        db,
        p,
        "environment.update",
        "environment",
        env.id,
        data={
            "slug": env.slug,
            "before": before,
            "after": {name: wanted[name] for name in before},
        },
    )
    db.commit()
    return env


def list_environments(db: Session, p: Principal) -> list[Environment]:
    return list(
        db.scalars(
            select(Environment)
            .where(Environment.workspace_id == p.workspace_id)
            .order_by(Environment.position, Environment.created_at)
        ).all()
    )


# ----------------------------------------------------------------------------- gate checks


def _check(name: str, ok: bool | str, detail: str, **data: Any) -> dict[str, Any]:
    status = ok if isinstance(ok, str) else ("PASS" if ok else "FAIL")
    return {"check": name, "status": status, "detail": detail, **({"data": data} if data else {})}


def _promotion_source(
    db: Session, env: Environment, digest: str, behavior: str | None = None
) -> Deployment | None:
    """A deployment of the same artifact in the predecessor environment that was observed
    healthy (or, for an unobservable environment, delivered) and not rolled back. With a
    behavioral fingerprint, one that ran with the same behavioral settings too (ADR-0024)."""
    rows = db.scalars(
        select(Deployment)
        .where(
            Deployment.environment_id == env.promote_from_id,
            Deployment.artifact_digest == digest,
            Deployment.status.in_(("HEALTHY", "SUPERSEDED", "DEPLOYED")),
        )
        .order_by(Deployment.created_at.desc())
    ).all()
    for d in rows:
        if behavior is not None and d.behavior_digest != behavior:
            continue
        if d.healthy_at is not None or (d.health_status == "not_observable" and d.deployed_at is not None):
            return d
    return None


def tested_behavior(decision: ReleaseDecision) -> tuple[dict[str, dict[str, str]], int]:
    """The behavioral fingerprints the decision's evidence ran on, with their settings (the
    deployments its runs executed against, as recorded in the evidence), and how many of its
    runs show no fingerprint at all."""
    return behavior_evaluated(decision.evidence or {})


def _behavior_check(
    decision: ReleaseDecision, digest: str, values: dict[str, str], *, rollback: bool
) -> dict[str, Any]:
    tested, undeclared = tested_behavior(decision)
    if digest in tested and len(tested) == 1 and not undeclared:
        return _check(
            "behavior_tested",
            True,
            "deploys the image with the behavioral settings the release was evaluated with",
            behavior_digest=digest,
        )
    if not tested:
        # the target declares behavior, so it is held to it: evidence that cannot show its
        # settings does not approve them (there is nothing a reviewer could approve instead)
        status, detail = (
            "FAIL",
            "the release's evidence does not show which behavioral settings were evaluated: its runs "
            "did not execute against a deployment whose target declares behavior. Evaluate the release "
            f"on one that runs {_settings(values)}",
        )
    elif set(tested) == {digest}:
        # every run that shows its settings used these, but a run that cannot show its settings
        # may have used any: the others do not vouch for it, whatever the release policy asks
        runs = len((decision.evidence or {}).get("evaluation_runs") or [])
        status, detail = (
            "FAIL",
            f"{undeclared} of the release's {runs} evaluation runs do not show which behavioral "
            "settings they ran with, so the evidence cannot show the release was evaluated only with "
            f"{_settings(values)}. Evaluate it again with every run against a deployment whose target "
            "declares behavior",
        )
    else:
        diffs = sorted({k for t in tested.values() for k in {*t, *values} if t.get(k) != values.get(k)})
        status, detail = (
            "FAIL",
            "the release was evaluated with other behavioral settings: "
            + "; ".join(
                f"{k}: evaluated {_or_unset(t.get(k) for t in tested.values())}, "
                f"deploying {values.get(k, '(unset)')}"
                for k in diffs
            )
            if diffs
            else "the release was evaluated on another image or behavior",
        )
    if rollback and status != "PASS":  # a rollback restores what served before; never hold it here
        status, detail = "WARN", detail + " (not enforced for a rollback)"
    return _check("behavior_tested", status, detail, behavior_digest=digest, evaluated=sorted(tested))


def _settings(values: dict[str, str]) -> str:
    return ", ".join(f"{k}={v}" for k, v in values.items())


def _or_unset(vals: Any) -> str:
    return " or ".join(sorted({v if v is not None else "(unset)" for v in vals}))


def _policy_check(
    db: Session, release: Release, decision: ReleaseDecision, *, rollback: bool
) -> dict[str, Any]:
    """Whether a reviewer approved the policy version the release was decided under, asked now: an
    approval that was withdrawn since is none (ADR-0035)."""
    pv = db.get(PolicyVersion, release.policy_version_id)
    pol = db.get(Policy, pv.policy_id) if pv else None
    approval = approvals_of(db, [pv.id]).get(pv.id) if pv else None
    decided = ((decision.evidence or {}).get("policy") or {}).get("digest")
    name = f"{pol.slug} v{pv.version}" if pol and pv else "the release's policy"
    data = {"policy": {"id": str(pol.id), "slug": pol.slug, "version": pv.version}} if pol and pv else {}
    if approval is not None and decided == approval.digest:
        return _check("policy_approved", True, f"{name} was approved by {approval.reviewer}", **data)
    detail = (
        f"no reviewer has approved {name}, the policy this release was decided under. Someone with the "
        "reviewer role who did not write it approves it on the policy's page; then deploy again"
        if approval is None
        else f"the decision was made under another text of {name} than the one that was approved"
    )
    if rollback:  # it restores what was let in before; during an incident that has to work
        return _check("policy_approved", "WARN", detail + " (not enforced for a rollback)", **data)
    return _check("policy_approved", False, detail, **data)


def _tests_check(db: Session, decision: ReleaseDecision, *, rollback: bool) -> dict[str, Any]:
    """Whether a reviewer read the tests the release was decided on, asked now (ADR-0036)."""
    tests = release_tests(db, decision.evidence or {})
    open_ = [t for t in tests if t["problem"] or t["approval"] is None]
    data = {"tests": [{k: t[k] for k in ("kind", "id", "version_id", "name") if k in t} for t in open_]}
    if any(t["kind"] != "judge" for t in tests) and not open_:
        read = ", ".join(sorted({f"{t['name']} by {t['approval']['reviewer']}" for t in tests}))
        return _check("tests_approved", True, f"the tests were approved: {read}")
    problem = next((t for t in open_ if t["problem"]), None)
    names = ", ".join(sorted({t["name"] for t in open_}))
    if not open_:
        detail = "the decision's evidence does not say which tests ran: evaluate the release again"
    elif problem:
        detail = f"{problem['name']}: {problem['problem']}"
    else:
        detail = (
            f"no reviewer has approved {names} as this release used it. Someone with the reviewer role who "
            "did not write what is new in it approves it on its page; if it changed since, run it again"
        )
    if rollback:
        return _check("tests_approved", "WARN", detail + " (not enforced for a rollback)", **data)
    return _check("tests_approved", False, detail, **data)


def _baseline_check(
    db: Session, release: Release, decision: ReleaseDecision, rollback: bool
) -> dict[str, Any] | None:
    """Whether a policy that limits how much worse a version may be compared it with one that served. Who
    makes the release picks the baseline: against a bad version nobody shipped, nothing is a step back."""
    pv = db.get(PolicyVersion, release.policy_version_id)
    limits = ((pv.definition or {}).get("regression") or {}) if pv else {}
    if release.baseline_run_id is None or limits.get("max_task_success_drop") is None:
        return None
    run = db.get(EvaluationRun, release.baseline_run_id)
    base = db.get(AgentVersion, run.agent_version_id) if run else None
    if base is None:
        return None
    # what served when this was decided, in each environment that takes only released versions
    since = func.coalesce(Deployment.healthy_at, Deployment.deployed_at)
    serving = db.execute(
        select(AgentVersion.id, AgentVersion.version)
        .join(Deployment, Deployment.agent_version_id == AgentVersion.id)
        .join(Environment, Environment.id == Deployment.environment_id)
        .where(
            Deployment.workspace_id == release.workspace_id,
            Deployment.agent_id == base.agent_id,
            Environment.gate == "release",
            since <= decision.created_at,
        )
        .ext(distinct_on(Deployment.environment_id))
        .order_by(Deployment.environment_id, since.desc())
    ).all()
    if not serving:
        return _check("baseline_served", True, "no released version was serving yet to compare with")
    if base.id in {i for i, _ in serving}:
        return _check("baseline_served", True, f"compared with {base.version}, which was serving")
    names = " or ".join(sorted({v for _, v in serving}))
    detail = (
        f"the release was compared with {base.version}, which was not serving when this was decided. Run the "
        f"tests on {names} and decide a release that has that run as its baseline"
    )
    if rollback:
        return _check("baseline_served", "WARN", detail + " (not enforced for a rollback)")
    return _check("baseline_served", False, detail)


def gate_checks(
    db: Session,
    env: Environment,
    av: AgentVersion,
    release: Release | None,
    *,
    rollback_of: Deployment | None = None,
    behavior: tuple[str, dict[str, str]] | None = None,
) -> tuple[str, list[dict[str, Any]], ReleaseDecision | None]:
    """Deterministic deployment checks. Returns (APPROVED | REVIEW_REQUIRED | BLOCKED, checks,
    the release decision that authorizes the deployment). `behavior` is the deployment's
    behavioral fingerprint and settings, when its target declares any."""
    checks: list[dict[str, Any]] = []
    try:
        target = get_target(env.target)
        checks.append(_check("target_configured", True, f"{env.target} ({target.adapter})"))
    except TargetConfigError as exc:
        checks.append(_check("target_configured", False, str(exc)))
        target = None

    art = av.artifact or {}
    bound = art.get("type") == "oci_image" and art.get("image_id") == av.artifact_digest
    checks.append(
        _check(
            "artifact_bound",
            bound,
            f"version {av.version} is bound to image {av.artifact_digest[:19]}…"
            if bound
            else f"version {av.version} has no deployable artifact "
            "(bind an OCI image when creating the version)",
        )
    )

    decision = None
    if env.gate == "release":
        if release is None:
            checks.append(
                _check("release_decision", False, f"'{env.slug}' only accepts a release with a PASS decision")
            )
        else:
            checks.append(
                _check(
                    "release_matches_version",
                    release.agent_version_id == av.id and release.artifact_digest == av.artifact_digest,
                    "the release is for exactly this version and artifact"
                    if release.artifact_digest == av.artifact_digest
                    else "the release's artifact digest differs from the version's bound artifact",
                )
            )
            decision = latest_decision(db, release.id)
            if decision is None:
                checks.append(_check("release_decision", False, "the release has not been evaluated"))
            else:
                status = {"PASS": "PASS", "REVIEW": "REVIEW"}.get(decision.decision, "FAIL")
                checks.append(
                    _check(
                        "release_decision",
                        status,
                        f"{decision.decision}: {decision.reason}",
                        decision_id=str(decision.id),
                        evidence_digest=decision.evidence_digest,
                    )
                )
                ev_digest = ((decision.evidence or {}).get("release") or {}).get("artifact_digest")
                checks.append(
                    _check(
                        "decision_artifact",
                        ev_digest == release.artifact_digest,
                        "the decision's evidence names this artifact"
                        if ev_digest == release.artifact_digest
                        else "the decision was made for a different artifact",
                    )
                )
                if env.require_approved_policy:
                    checks.append(_policy_check(db, release, decision, rollback=rollback_of is not None))
                if env.require_approved_tests:
                    checks.append(_tests_check(db, decision, rollback=rollback_of is not None))
                    if (c := _baseline_check(db, release, decision, rollback_of is not None)) is not None:
                        checks.append(c)
                if behavior is not None:
                    checks.append(_behavior_check(decision, *behavior, rollback=rollback_of is not None))
    elif release is not None:
        decision = latest_decision(db, release.id)

    if rollback_of is not None:
        checks.append(
            _check(
                "rollback_target",
                True,
                f"restores what previously served '{env.slug}' (rollback of {rollback_of.id})",
            )
        )
    elif env.promote_from_id:
        src_env = db.get(Environment, env.promote_from_id)
        src = _promotion_source(db, env, av.artifact_digest, behavior[0] if behavior else None)
        other = (
            src is None
            and behavior is not None
            and _promotion_source(db, env, av.artifact_digest) is not None
        )
        checks.append(
            _check(
                "promotion",
                src is not None,
                f"promoted from '{src_env.slug if src_env else '?'}' (deployment {src.id})"
                if src
                else f"this artifact ran healthy in '{src_env.slug if src_env else '?'}' only with other "
                f"behavioral settings; promote {_settings(behavior[1])} there first"
                if other and behavior
                else f"this artifact has not run healthy in '{src_env.slug if src_env else '?'}'; "
                "promote it there first",
                **({"source_deployment_id": str(src.id)} if src else {}),
            )
        )

    if target is not None and target.require_labels.get("org.agentrel.agent"):
        agent = db.get(Agent, av.agent_id)
        want = target.require_labels["org.agentrel.agent"]
        ok = agent is not None and agent.slug == want
        checks.append(_check("target_accepts_agent", ok, f"target '{env.target}' hosts agent '{want}'"))

    statuses = {c["status"] for c in checks}
    outcome = "BLOCKED" if "FAIL" in statuses else "REVIEW_REQUIRED" if "REVIEW" in statuses else "APPROVED"
    return outcome, checks, decision


# ----------------------------------------------------------------------------- requests


def _new_deployment(
    db: Session,
    p: Principal | None,
    env: Environment,
    av: AgentVersion,
    release: Release | None,
    reason: str,
    *,
    rollback_of: Deployment | None = None,
    restore: Deployment | None = None,
) -> Deployment:
    actor = p.email if p else SYSTEM
    adapter: str
    recorded: dict[str, Any] = {}
    behavior: tuple[str, dict[str, str]] | None = None
    config_check: dict[str, Any] | None = None
    try:
        target = get_target(env.target)  # the operator must still configure the target
        if restore is not None and restore.target == env.target and restore.target_config:
            # a rollback restores the configuration with the image: same image, same settings
            target = target_from_snapshot(restore.target_config)
            config_check = _check(
                "config_restored",
                True,
                f"runs with the target configuration of deployment {restore.id} ({restore.config_ref})",
            )
        elif restore is not None:
            config_check = _check(
                "config_restored",
                "WARN",
                f"deployment {restore.id} recorded no target configuration; runs with the current one",
            )
        cref, adapter = config_ref(env.target, target), target.adapter
        recorded = snapshot(target)
        bdigest = behavior_digest(av.artifact_digest, target)
        behavior = (bdigest, behavior_of(target)) if bdigest else None
    except TargetConfigError:
        cref, adapter = f"{env.target}@missing", "none"
    current = active_deployment(db, env.id)
    dep = Deployment(
        workspace_id=env.workspace_id,
        environment_id=env.id,
        agent_id=av.agent_id,
        agent_version_id=av.id,
        release_id=release.id if release else None,
        artifact_digest=av.artifact_digest,
        artifact=av.artifact or {},
        target=env.target,
        adapter=adapter,
        config_ref=cref,
        target_config=recorded,
        behavior_digest=behavior[0] if behavior else None,
        kind="rollback" if rollback_of else "deploy",
        previous_deployment_id=current.id if current else None,
        rollback_of_id=rollback_of.id if rollback_of else None,
        requested_by=actor,
        reason=reason,
        status="CREATED",
        health_status="unknown",
        active=False,
        checks=[],
        details={},
    )
    outcome, checks, decision = gate_checks(db, env, av, release, rollback_of=rollback_of, behavior=behavior)
    if decision is not None:
        dep.release_decision_id, dep.decision, dep.evidence_digest = (
            decision.id,
            decision.decision,
            decision.evidence_digest,
        )
    dep.checks = checks + ([config_check] if config_check else [])
    db.add(dep)
    db.flush()
    db.add(
        DeploymentEvent(
            deployment_id=dep.id,
            workspace_id=dep.workspace_id,
            from_status=None,
            to_status="CREATED",
            actor=actor,
            reason=reason[:2000],
        )
    )
    _transition(db, dep, "EVALUATING", actor, "deterministic deployment checks")
    failed = [c["check"] for c in checks if c["status"] != "PASS"]
    _transition(
        db,
        dep,
        outcome,
        actor,
        "all deployment checks passed" if not failed else f"checks not passed: {', '.join(failed)}",
        {"checks": checks},
    )
    _audit(
        db,
        p,
        {"APPROVED": "approved", "BLOCKED": "blocked", "REVIEW_REQUIRED": "review_required"}[outcome],
        dep,
        environment=env.slug,
        version=av.version,
        release_id=str(release.id) if release else None,
        failed_checks=failed,
        kind=dep.kind,
    )
    if outcome == "APPROVED":
        queue.enqueue(
            db,
            "deployment.execute",
            {"deployment_id": str(dep.id)},
            workspace_id=dep.workspace_id,
            dedupe_key=f"deploy:{dep.id}",
            priority=5,
        )
    return dep


def request_deployment(
    db: Session,
    p: Principal,
    *,
    environment: str,
    release_id: UUID | None,
    agent_version_id: UUID | None,
    reason: str,
) -> Deployment:
    env = get_environment(db, p, environment)
    _require_role(p, env)
    release = None
    if release_id:
        release = db.get(Release, release_id)
        if release is None or release.workspace_id != p.workspace_id:
            raise NotFound("release not found")
        if agent_version_id and agent_version_id != release.agent_version_id:
            raise ValidationFailed("agent_version_id does not match the release")
        agent_version_id = release.agent_version_id
    if agent_version_id is None:
        raise ValidationFailed("give release_id (or agent_version_id for an ungated environment)")
    av = db.get(AgentVersion, agent_version_id)
    if av is None or av.workspace_id != p.workspace_id:
        raise NotFound("agent version not found")
    ensure_active(db, av.agent_id)
    _lock_env(db, env)
    dep = _new_deployment(db, p, env, av, release, reason)
    db.commit()
    return dep


def restores_something(target: Deployment, current: Deployment) -> bool:
    """A rollback must change what runs: another image, or the same image with another recorded
    configuration (a model, prompt or setting changed by redeploying the same image). A
    deployment that recorded no configuration cannot bring one back, so with the same image it
    restores nothing."""
    if target.artifact_digest != current.artifact_digest:
        return True
    return bool(target.target_config) and target.config_ref != current.config_ref


def rollback_candidate(db: Session, current: Deployment) -> Deployment | None:
    rows = db.scalars(
        select(Deployment)
        .where(
            Deployment.environment_id == current.environment_id,
            Deployment.id != current.id,
            Deployment.agent_id == current.agent_id,
            Deployment.status == "SUPERSEDED",
            Deployment.created_at < current.created_at,
        )
        .order_by(Deployment.deployed_at.desc())
    ).all()
    for d in rows:
        if _withdrawn(db, d):
            continue  # its gate would refuse it, and an older one may still be allowed
        healthy = d.healthy_at is not None or d.health_status == "not_observable"
        if healthy and restores_something(d, current):
            return d
    return None


def _withdrawn(db: Session, dep: Deployment) -> bool:
    """Somebody took back what was decided about its artifact, and nobody let it through since (ADR-0037)."""
    if not last_withdrawals(db, dep.workspace_id, [dep.artifact_digest]):
        return False
    decision = latest_decision(db, dep.release_id) if dep.release_id else None
    return decision is None or decision.decision != "PASS"


def _start_rollback(
    db: Session, p: Principal | None, current: Deployment, target_dep: Deployment, reason: str
) -> Deployment:
    env = db.get(Environment, current.environment_id)
    av = db.get(AgentVersion, target_dep.agent_version_id)
    assert env is not None and av is not None
    release = db.get(Release, target_dep.release_id) if target_dep.release_id else None
    outcome, checks, _ = gate_checks(db, env, av, release, rollback_of=current)
    if outcome != "APPROVED":
        failed = [c for c in checks if c["status"] != "PASS"]
        _audit(
            db,
            p,
            "rollback_refused",
            current,
            to_deployment_id=str(target_dep.id),
            failed_checks=[c["check"] for c in failed],
        )
        db.commit()
        raise Conflict(
            "rollback refused: the previous artifact is no longer authorized for this environment ("
            + "; ".join(f"{c['check']}: {c['detail']}" for c in failed)
            + ")"
        )
    actor = p.email if p else SYSTEM
    pre = current.status
    current.details = {**(current.details or {}), "pre_rollback_status": pre}
    _transition(db, current, "ROLLING_BACK", actor, reason, {"to_deployment_id": str(target_dep.id)})
    _audit(db, p, "rollback_requested", current, to_deployment_id=str(target_dep.id), reason=reason)
    return _new_deployment(
        db, p, env, av, release, f"rollback: {reason}", rollback_of=current, restore=target_dep
    )


def request_rollback(
    db: Session, p: Principal, dep_id: UUID, *, reason: str, to_deployment_id: UUID | None
) -> Deployment:
    current = get_deployment(db, p, dep_id)
    env = db.get(Environment, current.environment_id)
    assert env is not None
    _require_role(p, env)
    _lock_env(db, env)
    db.refresh(current)
    if not current.active or current.status not in ("DEPLOYED", "HEALTHY", "UNHEALTHY"):
        raise Conflict(f"only the serving deployment can be rolled back (status {current.status})")
    if to_deployment_id:
        target_dep = get_deployment(db, p, to_deployment_id)
        ok = (
            target_dep.environment_id == current.environment_id
            and target_dep.agent_id == current.agent_id
            and restores_something(target_dep, current)
            and target_dep.status == "SUPERSEDED"
            and (target_dep.healthy_at is not None or target_dep.health_status == "not_observable")
        )
        if not ok:
            raise Conflict(
                "rollback target must be an earlier deployment of the same agent, with a different "
                "artifact or recorded configuration, that served this environment and was observed "
                "healthy"
            )
    else:
        cand = rollback_candidate(db, current)
        if cand is None:
            raise Conflict("no earlier healthy deployment in this environment to roll back to")
        target_dep = cand
    new = _start_rollback(db, p, current, target_dep, reason)
    db.commit()
    return new


def request_health_check(db: Session, p: Principal, dep_id: UUID) -> Deployment:
    dep = get_deployment(db, p, dep_id)
    if not dep.active:
        raise Conflict("only the serving deployment can be health-checked")
    queue.enqueue(
        db,
        "deployment.health",
        {"deployment_id": str(dep.id)},
        workspace_id=dep.workspace_id,
        dedupe_key=f"health:{dep.id}:{utcnow():%Y%m%d%H%M%S}",
        priority=20,
    )
    db.commit()
    return dep


# ----------------------------------------------------------------------------- worker


def _deploy_request(db: Session, dep: Deployment) -> DeployRequest:
    env = db.get(Environment, dep.environment_id)
    av = db.get(AgentVersion, dep.agent_version_id)
    agent = db.get(Agent, dep.agent_id)
    assert env is not None and av is not None and agent is not None
    target = get_target(dep.target)
    if dep.kind == "rollback" and dep.target_config:
        # the configuration the restored deployment ran with, as recorded at approval
        target = target_from_snapshot(dep.target_config)
    if config_ref(dep.target, target) != dep.config_ref:
        raise DeployError(
            "the target configuration changed after the deployment was approved; request it again"
        )
    return DeployRequest(
        deployment_id=str(dep.id),
        environment=env.slug,
        agent=agent.slug,
        version=av.version,
        artifact_digest=dep.artifact_digest,
        artifact=dep.artifact or {},
        target_name=dep.target,
        target=target,
        config_ref=dep.config_ref,
        release={
            "id": str(dep.release_id),
            "decision_id": str(dep.release_decision_id),
            "decision": dep.decision,
            "evidence_digest": dep.evidence_digest,
        }
        if dep.release_id
        else None,
        behavior={"keys": sorted(behavior_of(target)), "digest": dep.behavior_digest}
        if dep.behavior_digest
        else None,
        attestation=_attestation_of(db, dep),
    )


def _attestation_of(db: Session, dep: Deployment) -> dict[str, Any] | None:
    """The signed decision that authorized the deployment (ADR-0025), when it was signed."""
    if not dep.release_decision_id:
        return None
    dec = db.get(ReleaseDecision, dep.release_decision_id)
    return dec.attestation if dec else None


def _fail(db: Session, dep: Deployment, error: str) -> None:
    dep.error = error[:2000]
    dep.ended_at = utcnow()
    _transition(db, dep, "FAILED", SYSTEM, error)
    _audit(db, None, "failed", dep, error=error[:500])
    if dep.rollback_of_id:
        prev = db.get(Deployment, dep.rollback_of_id, with_for_update=True)
        if prev is not None and prev.status == "ROLLING_BACK":
            back = (prev.details or {}).get("pre_rollback_status", "UNHEALTHY")
            _transition(
                db, prev, back, SYSTEM, "rollback could not be completed; the deployment keeps serving"
            )


def _activate(db: Session, dep: Deployment, result_endpoint: str | None, details: dict[str, Any]) -> None:
    prev = db.scalars(
        select(Deployment)
        .where(Deployment.environment_id == dep.environment_id, Deployment.active)
        .with_for_update()
    ).first()
    now = utcnow()
    if prev is not None and prev.id != dep.id:
        prev.active, prev.ended_at = False, now
        db.flush()
        if dep.kind == "rollback" and prev.id == dep.rollback_of_id and prev.status == "ROLLING_BACK":
            _transition(db, prev, "ROLLED_BACK", SYSTEM, f"replaced by rollback deployment {dep.id}")
            _audit(db, None, "rolled_back", prev, restored_deployment_id=str(dep.id))
        elif prev.status in SERVING and prev.status != "ROLLING_BACK":
            _transition(db, prev, "SUPERSEDED", SYSTEM, f"replaced by deployment {dep.id}")
    dep.active, dep.deployed_at, dep.endpoint = True, now, result_endpoint
    dep.details = {**(dep.details or {}), "deploy": details}
    _transition(db, dep, "DEPLOYED", SYSTEM, "adapter deployed the artifact", {"endpoint": result_endpoint})
    _audit(db, None, "deployed", dep, endpoint=result_endpoint)


LOOKS = 3  # in a row, before a version that has worked is rolled back by itself


def _apply_health(
    db: Session,
    dep: Deployment,
    status: str,
    details: dict[str, Any],
    *,
    post_deploy: bool,
    seen: bool = True,
) -> None:
    """`seen=False`: nobody could look, which counts as unhealthy but says nothing about the version."""
    now = utcnow()
    dep.health_checked_at = now
    kept = {**(dep.details or {}), "last_health": {**details, "status": status, "at": now.isoformat()}}
    if "restarts" in details:  # it may answer again by now, and still end every hour
        more = details["restarts"] - (kept.get("restarts") or 0)
        if more > 0:
            times = "once" if more == 1 else f"{more} times"
            _event(db, dep, f"the container ended and was started again {times} since the last look")
        kept["restarts"] = details["restarts"]  # fewer than before: somebody started it, and it counts anew
    if status == "unhealthy":
        if seen:
            sick = kept.get("unhealthy") or {"since": now.isoformat(), "looks": 0}
            kept["unhealthy"] = {**sick, "looks": sick["looks"] + 1}
    else:
        kept.pop("unhealthy", None)
    dep.details = kept
    if status == "not_observable":
        dep.health_status = "not_observable"
        return
    new, before = "HEALTHY" if status == "healthy" else "UNHEALTHY", dep.status
    dep.health_status = status
    if dep.status != new and dep.status in ("DEPLOYED", "HEALTHY", "UNHEALTHY"):
        why = details.get("reason") if status == "unhealthy" else None
        _transition(
            db, dep, new, SYSTEM, f"health check {status}" + (f": {why}" if why else ""), {"health": details}
        )
        _audit(db, None, status, dep)
    if new == "HEALTHY" and dep.healthy_at is None:
        dep.healthy_at = now
    if new == "UNHEALTHY" and before != "UNHEALTHY":
        alerts.emit_deployment(db, dep, "deployment.unhealthy", details.get("reason"))
    if new != "UNHEALTHY" or dep.status != "UNHEALTHY":
        return
    env = db.get(Environment, dep.environment_id)
    assert env is not None
    if post_deploy:
        tried = dep.details.get("auto_rollback_tried")  # once: a rollback that failed would repeat
        if dep.kind == "deploy" and not tried:
            dep.details = {**dep.details, "auto_rollback_tried": True}
            if env.auto_rollback:
                _roll_back_by_itself(db, dep, "post-deployment health check failed")
    elif seen and not (details.get("replaced") or details.get("stopped")):
        _roll_back_later(db, env, dep, now)


def _roll_back_later(db: Session, env: Environment, dep: Deployment, now: datetime) -> None:
    """A version that worked and has not for `rollback_after_minutes` (ADR-0047). Once per outage."""
    sick = dep.details["unhealthy"]
    waited = now - datetime.fromisoformat(sick["since"])
    minutes = env.rollback_after_minutes
    if not minutes or sick.get("tried") or sick["looks"] < LOOKS or waited < timedelta(minutes=minutes):
        return
    busy = select(Deployment.id).where(
        Deployment.environment_id == env.id, Deployment.status.in_(IN_PROGRESS)
    )
    if db.scalar(busy.limit(1)) is not None:
        return  # somebody is already putting another version there
    dep.details = {**dep.details, "unhealthy": {**sick, "tried": True}}
    if dep.kind == "rollback" and dep.requested_by == SYSTEM:
        # an outage of something every version needs would walk back through all of them
        _event(db, dep, "automatic rollback skipped: an automatic rollback brought this version back")
        return
    _roll_back_by_itself(db, dep, f"unhealthy for {int(waited.total_seconds() // 60)} minutes")


def _event(db: Session, dep: Deployment, reason: str) -> None:
    db.add(
        DeploymentEvent(
            deployment_id=dep.id,
            workspace_id=dep.workspace_id,
            from_status=dep.status,
            to_status=dep.status,
            actor=SYSTEM,
            reason=reason[:2000],
        )
    )


def _roll_back_by_itself(db: Session, dep: Deployment, why: str) -> None:
    cand = rollback_candidate(db, dep)
    if cand is None:
        _event(db, dep, "automatic rollback skipped: no earlier healthy deployment")
        return
    try:
        db.flush()
        _start_rollback(db, None, dep, cand, f"automatic rollback: {why}")
    except Conflict as exc:
        _event(db, dep, str(exc))
        return
    av = db.get(AgentVersion, cand.agent_version_id)
    to = av.version if av else str(cand.id)
    alerts.emit_deployment(db, dep, "deployment.rolled_back", f"{why}; going back to {to}")


def handle_execute(job: ClaimedJob) -> None:
    dep_id = UUID(job.payload["deployment_id"])
    with session_scope() as db:
        dep = db.get(Deployment, dep_id, with_for_update=True)
        # an earlier attempt can have deployed it and stopped before it saw whether it works
        unseen = dep is not None and dep.active and dep.status == "DEPLOYED" and not dep.health_checked_at
        if dep is None or not (unseen or dep.status in ("APPROVED", "DEPLOYING")):
            return
        try:
            req = _deploy_request(db, dep)
        except (DeployError, TargetConfigError) as exc:
            if unseen:
                raise
            _fail(db, dep, str(exc))
            return
        if dep.status == "APPROVED":
            _transition(db, dep, "DEPLOYING", SYSTEM, f"adapter {dep.adapter} on target {dep.target}")
        adapter_name = dep.adapter
    adapter = get_adapter(adapter_name)
    if unseen:
        _post_deploy_health(job, dep_id, adapter, req)
        return
    # The adapter call happens outside any transaction and can outlast the lease. Each outcome
    # is recorded only while this attempt still holds the job (the job row stays locked until
    # the write commits): a worker whose lease expired must not overwrite the attempt that took
    # the job over, which is deploying the same artifact itself.
    try:
        result = adapter.deploy(req)
    except DeployError as exc:
        with session_scope() as db:
            if not queue.holds(db, job):
                log.warning(
                    "deployment outcome dropped: the job was taken over", extra={"deployment_id": str(dep_id)}
                )
                return
            dep = db.get(Deployment, dep_id, with_for_update=True)
            if dep is not None and dep.status == "DEPLOYING":
                _fail(db, dep, str(exc))
        return
    with session_scope() as db:
        if not queue.holds(db, job):
            log.warning(
                "deployment outcome dropped: the job was taken over", extra={"deployment_id": str(dep_id)}
            )
            return
        dep = db.get(Deployment, dep_id, with_for_update=True)
        assert dep is not None
        if dep.status != "DEPLOYING":
            return
        _activate(db, dep, result.endpoint, result.details)
    _post_deploy_health(job, dep_id, adapter, req)


def _post_deploy_health(job: ClaimedJob, dep_id: UUID, adapter: Any, req: DeployRequest) -> None:
    health = adapter.health(req)
    with session_scope() as db:
        if not queue.holds(db, job):
            return  # the attempt that took over checks health itself
        dep = db.get(Deployment, dep_id, with_for_update=True)
        assert dep is not None
        _apply_health(db, dep, health.status, health.details, post_deploy=True)


def on_execute_exhausted(job: ClaimedJob, error: str) -> None:
    with session_scope() as db:
        dep = db.get(Deployment, UUID(job.payload["deployment_id"]), with_for_update=True)
        if dep is not None and dep.status in ("APPROVED", "DEPLOYING"):
            _fail(db, dep, f"deployment job failed: {error}")
        elif dep is not None and dep.status == "DEPLOYED" and not dep.health_checked_at:
            _not_checked(db, dep, error)


def _not_checked(db: Session, dep: Deployment, error: str) -> None:
    """Nobody could see whether what serves works, and that is not the same as working."""
    if dep.active and dep.status in ("DEPLOYED", "HEALTHY", "UNHEALTHY"):
        why = {"reason": f"the health check could not be done: {error[:500]}"}
        _apply_health(db, dep, "unhealthy", why, post_deploy=dep.healthy_at is None, seen=False)


def on_health_exhausted(job: ClaimedJob, error: str) -> None:
    with session_scope() as db:
        dep = db.get(Deployment, UUID(job.payload["deployment_id"]), with_for_update=True)
        if dep is not None:
            _not_checked(db, dep, error)


def schedule_health(db: Session, at: datetime) -> None:
    """A health check of every serving deployment, once per `deployment_health_minutes`."""
    minutes = get_settings().deployment_health_minutes
    if not minutes:
        return
    period = int(at.timestamp() // (60 * minutes))
    for dep in db.scalars(
        select(Deployment).where(
            Deployment.active,
            Deployment.status.in_(("DEPLOYED", "HEALTHY", "UNHEALTHY")),
            Deployment.health_status != "not_observable",
        )
    ):
        queue.enqueue(
            db,
            "deployment.health",
            {"deployment_id": str(dep.id), "periodic": True},
            workspace_id=dep.workspace_id,
            dedupe_key=f"health:{dep.id}:every{minutes}:{period}",
        )


def handle_health(job: ClaimedJob) -> None:
    dep_id = UUID(job.payload["deployment_id"])
    with session_scope() as db:
        dep = db.get(Deployment, dep_id)
        if dep is None or not dep.active or dep.status not in ("DEPLOYED", "HEALTHY", "UNHEALTHY"):
            return
        try:
            req = _deploy_request(db, dep)
        except (DeployError, TargetConfigError) as exc:
            _not_checked(db, dep, str(exc))
            return
        # A look every few minutes at what works sends no real request: that can cost a model call.
        # One that did not work has to pass it again.
        smoke = dep.status != "HEALTHY" or not job.payload.get("periodic")
        adapter_name = dep.adapter
    health = get_adapter(adapter_name).health(req, timeout_s=5, smoke=smoke)
    with session_scope() as db:
        # the environment before the deployment, as a request to deploy or roll back locks them
        of = select(Deployment.environment_id).where(Deployment.id == dep_id).scalar_subquery()
        db.execute(select(Environment.id).where(Environment.id == of).with_for_update())
        dep = db.get(Deployment, dep_id, with_for_update=True)
        if dep is not None and dep.active:
            _apply_health(db, dep, health.status, health.details, post_deploy=dep.healthy_at is None)


# ----------------------------------------------------------------------------- evaluation runs


def run_target(
    db: Session, p: Principal, av: AgentVersion, *, deployment_id: UUID | None, environment: str | None
) -> dict[str, Any]:
    """Pins an evaluation run to a serving deployment: the run then exercises the deployed
    artifact instead of the endpoint in the version's adapter config (artifact provenance)."""
    if environment:
        env = get_environment(db, p, environment)
        dep = active_deployment(db, env.id)
        if dep is None:
            raise Conflict(f"nothing is deployed in '{env.slug}'")
    else:
        assert deployment_id is not None
        dep = get_deployment(db, p, deployment_id)
        found = db.get(Environment, dep.environment_id)
        assert found is not None
        env = found
    if not dep.active or dep.status != "HEALTHY" or not dep.endpoint:
        raise Conflict(f"deployment {dep.id} is not serving and healthy (status {dep.status})")
    if dep.agent_version_id != av.id:
        raise ValidationFailed("the deployment runs a different agent version")
    if (av.adapter_config or {}).get("type") != "http":
        raise ValidationFailed("only HTTP agents can be evaluated against a deployment")
    return {
        "deployment_id": str(dep.id),
        "environment": env.slug,
        "artifact_digest": dep.artifact_digest,
        "endpoint": dep.endpoint,
        "config_ref": dep.config_ref,
    }


def _rebase(url: str, origin: str) -> str:
    u, o = urlsplit(url), urlsplit(origin)
    return urlunsplit((o.scheme, o.netloc, u.path, u.query, u.fragment))


def retarget_adapter_config(cfg: dict[str, Any], target: dict[str, Any] | None) -> dict[str, Any]:
    """Agent endpoint and health check move to the deployment; state endpoints (the system of
    record) stay where the version's config points."""
    if not target:
        return cfg
    out = dict(cfg)
    out["endpoint"] = _rebase(cfg["endpoint"], target["endpoint"])
    if cfg.get("health_check"):
        out["health_check"] = {
            **cfg["health_check"],
            "url": _rebase(cfg["health_check"]["url"], target["endpoint"]),
        }
    return out


def target_still_serving(db: Session, target: dict[str, Any] | None) -> bool:
    if not target:
        return True
    dep = db.get(Deployment, UUID(target["deployment_id"]))
    return dep is not None and dep.active and dep.artifact_digest == target["artifact_digest"]


def _recorded_behavior(dep: Deployment) -> dict[str, str]:
    cfg = dep.target_config or {}
    env = cfg.get("env") or {}
    return {k: env[k] for k in sorted(cfg.get("behavior") or []) if k in env}


def run_provenance(db: Session, run: Any) -> dict[str, Any] | None:
    target = (run.config or {}).get("target")
    if not target:
        return None
    dep = db.get(Deployment, UUID(target["deployment_id"]))
    if dep is None:
        return {**target, "valid": False, "reason": "deployment not found"}
    served = (
        dep.deployed_at is not None
        and run.started_at is not None
        and dep.deployed_at <= run.started_at
        and (dep.ended_at is None or (run.finished_at is not None and dep.ended_at >= run.finished_at))
    )
    return {
        "deployment_id": str(dep.id),
        "environment": target.get("environment"),
        "artifact_digest": dep.artifact_digest,
        "config_ref": dep.config_ref,
        "behavior_digest": dep.behavior_digest,
        "behavior": _recorded_behavior(dep),
        "served_whole_run": served,
    }


# ----------------------------------------------------------------------------- output


Refs = dict[tuple[type, UUID], Any]


def load_refs(db: Session, deps: list[Deployment | None]) -> Refs:
    """The agents, versions, environments and releases a list of deployments names, four queries
    in all. Held here because the session's identity map keeps rows only while something refers to
    them: a `db.get` per deployment would go back to the database for each one."""
    deps_ = [d for d in deps if d is not None]
    refs: Refs = {}
    wanted: list[tuple[Any, set[UUID]]] = [
        (Agent, {d.agent_id for d in deps_}),
        (AgentVersion, {d.agent_version_id for d in deps_}),
        (Environment, {d.environment_id for d in deps_}),
        (Release, {d.release_id for d in deps_ if d.release_id}),
    ]
    for model, ids in wanted:
        if ids:
            for row in db.scalars(select(model).where(model.id.in_(ids))):
                refs[(model, row.id)] = row
    return refs


def _ref(db: Session, refs: Refs | None, model: type, key: UUID | None) -> Any:
    if key is None:
        return None
    if refs is not None and (model, key) in refs:
        return refs[(model, key)]
    return db.get(model, key)


def deployment_brief(db: Session, dep: Deployment | None, refs: Refs | None = None) -> dict[str, Any] | None:
    if dep is None:
        return None
    av = _ref(db, refs, AgentVersion, dep.agent_version_id)
    agent = _ref(db, refs, Agent, dep.agent_id)
    env = _ref(db, refs, Environment, dep.environment_id)
    rel = _ref(db, refs, Release, dep.release_id)
    return {
        "id": dep.id,
        "kind": dep.kind,
        "status": dep.status,
        "health_status": dep.health_status,
        "active": dep.active,
        "environment": env.slug if env else None,
        "agent": {"id": agent.id, "slug": agent.slug, "name": agent.name} if agent else None,
        "agent_version": {"id": av.id, "version": av.version} if av else None,
        "release": {"id": rel.id, "name": rel.name} if rel else None,
        "decision": dep.decision,
        "artifact_digest": dep.artifact_digest,
        "artifact_reference": (dep.artifact or {}).get("reference"),
        "endpoint": dep.endpoint,
        "requested_by": dep.requested_by,
        "created_at": dep.created_at,
        "deployed_at": dep.deployed_at,
        "healthy_at": dep.healthy_at,
        "ended_at": dep.ended_at,
    }


def deployment_out(
    db: Session, dep: Deployment, detail: bool = False, refs: Refs | None = None
) -> dict[str, Any]:
    out = deployment_brief(db, dep, refs)
    assert out is not None
    out.update(
        {
            "target": dep.target,
            "adapter": dep.adapter,
            "config_ref": dep.config_ref,
            "behavior_digest": dep.behavior_digest,
            "behavior": _recorded_behavior(dep),
            "reason": dep.reason,
            "checks": dep.checks,
            "error": dep.error,
            "release_decision_id": dep.release_decision_id,
            "evidence_digest": dep.evidence_digest,
            "previous_deployment_id": dep.previous_deployment_id,
            "rollback_of_id": dep.rollback_of_id,
            "health_checked_at": dep.health_checked_at,
        }
    )
    if detail:
        out["artifact"] = dep.artifact
        out["details"] = dep.details
        out["previous"] = deployment_brief(
            db, db.get(Deployment, dep.previous_deployment_id) if dep.previous_deployment_id else None
        )
        out["events"] = [
            {
                "id": e.id,
                "from": e.from_status,
                "to": e.to_status,
                "actor": e.actor,
                "reason": e.reason,
                "at": e.created_at,
            }
            for e in db.scalars(
                select(DeploymentEvent)
                .where(DeploymentEvent.deployment_id == dep.id)
                .order_by(DeploymentEvent.created_at, DeploymentEvent.id)
            ).all()
        ]
        cand = rollback_candidate(db, dep) if dep.active else None
        out["rollback_candidate"] = deployment_brief(db, cand)
    return out


def environment_out(db: Session, env: Environment) -> dict[str, Any]:
    return environments_out(db, [env])[0]


def environments_out(db: Session, envs: list[Environment]) -> list[dict[str, Any]]:
    """Each environment with its active and latest deployments: a fixed number of queries
    however many environments there are."""
    from agentrel_api.modules.deployments.targets import describe

    targets = load_targets()
    ids = [e.id for e in envs]
    by_id = {e.id: e for e in envs}
    missing = {e.promote_from_id for e in envs if e.promote_from_id and e.promote_from_id not in by_id}
    if missing:
        by_id.update({e.id: e for e in db.scalars(select(Environment).where(Environment.id.in_(missing)))})
    active: dict[UUID, Deployment] = {}
    last: dict[UUID, Deployment] = {}
    if ids:
        for d in db.scalars(select(Deployment).where(Deployment.environment_id.in_(ids), Deployment.active)):
            active.setdefault(d.environment_id, d)
        for d in db.scalars(
            select(Deployment)
            .where(Deployment.environment_id.in_(ids))
            .ext(distinct_on(Deployment.environment_id))
            .order_by(Deployment.environment_id, Deployment.created_at.desc())
        ):
            last[d.environment_id] = d
    refs = load_refs(db, [*active.values(), *last.values()])
    out = []
    for env in envs:
        t = targets.get(env.target)
        src = by_id.get(env.promote_from_id) if env.promote_from_id else None
        out.append(
            {
                "id": env.id,
                "slug": env.slug,
                "name": env.name,
                "kind": env.kind,
                "description": env.description,
                "gate": env.gate,
                "promote_from": src.slug if src else None,
                "required_role": env.required_role,
                "auto_rollback": env.auto_rollback,
                "rollback_after_minutes": env.rollback_after_minutes,
                **{name: getattr(env, name) for name in REQUIREMENTS},
                "position": env.position,
                "target": describe(env.target, t) if t else {"name": env.target, "missing": True},
                "active": deployment_brief(db, active.get(env.id), refs),
                "last": deployment_brief(db, last.get(env.id), refs),
            }
        )
    return out
