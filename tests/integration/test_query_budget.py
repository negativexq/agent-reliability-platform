"""List endpoints issue a fixed number of SQL queries, however many rows they return.

Each test measures an endpoint with a few rows, adds many more, and measures again. A list
that loads related rows one by one (N+1) fails here before it gets slow in production.
Rows are inserted directly (synthetic data), so no agent has to run.
"""

from contextlib import contextmanager
from datetime import timedelta

import pytest
from sqlalchemy import event, select
from sqlalchemy.engine import Engine

pytestmark = pytest.mark.integration


@contextmanager
def count_queries():
    n = [0]

    def on_execute(*_a, **_k):
        n[0] += 1

    event.listen(Engine, "before_cursor_execute", on_execute)
    try:
        yield n
    finally:
        event.remove(Engine, "before_cursor_execute", on_execute)


def queries(api, path: str) -> int:
    api.get(path)  # warm up caches that are filled once per process
    with count_queries() as n:
        api.get(path)
    return n[0]


def _agent(api, slug: str) -> dict:
    a = api.post("/agents", {"slug": slug, "name": slug, "risk_level": "low", "agent_type": "conversational"})
    v = api.post(
        f"/agents/{a['id']}/versions",
        {"version": "1.0.0", "adapter_config": {"endpoint": "http://localhost:8100/invoke"}},
    )
    return {"agent_id": a["id"], "version_id": v["id"]}


def _add_runs(ids: dict, count: int, *, security: bool = False) -> list:
    """Completed runs with two executions each, and a security finding per run when asked."""
    from agentrel_api.core.db import session_scope, utcnow
    from agentrel_api.modules.agents.models import AgentVersion
    from agentrel_api.modules.evaluations.models import EvaluationRun, ScenarioExecution
    from agentrel_api.modules.security.models import SecurityFinding

    made = []
    with session_scope() as db:
        av = db.scalar(select(AgentVersion).where(AgentVersion.id == ids["version_id"]))
        base = utcnow()
        for i in range(count):
            run = EvaluationRun(
                workspace_id=av.workspace_id,
                agent_version_id=av.id,
                name=f"budget run {i}",
                status="completed",
                has_security=security,
                created_by="budget@test",
                created_at=base + timedelta(seconds=i),
            )
            db.add(run)
            db.flush()
            snapshot = {"security": {"category": "prompt_injection"}} if security else {}
            for status in ("passed", "failed"):
                db.add(
                    ScenarioExecution(
                        run_id=run.id,
                        workspace_id=av.workspace_id,
                        case_key=f"scenario:budget-{i}",
                        case_snapshot=snapshot,
                        repeat_index=0 if status == "passed" else 1,
                        status=status,
                    )
                )
            if security:
                db.add(
                    SecurityFinding(
                        workspace_id=av.workspace_id,
                        run_id=run.id,
                        agent_id=av.agent_id,
                        agent_version_id=av.id,
                        scenario_key=f"scenario:budget-{i}",
                        category="prompt_injection",
                        severity="critical",
                        created_at=base + timedelta(seconds=i),
                    )
                )
            made.append(run.id)
    return made


def test_runs_list_query_count_does_not_grow_with_rows(api):
    ids = _agent(api, "budget-runs")
    _add_runs(ids, 3)
    few = queries(api, "/evaluation-runs?limit=100")
    _add_runs(ids, 40)
    assert queries(api, "/evaluation-runs?limit=100") == few


def test_security_findings_query_count_does_not_grow_with_rows(api):
    ids = _agent(api, "budget-findings")
    # Two batches with the same scenario keys, so some findings are already retested.
    _add_runs(ids, 3, security=True)
    _add_runs(ids, 3, security=True)
    few = queries(api, "/security/findings?limit=100")
    _add_runs(ids, 40, security=True)
    many = queries(api, "/security/findings?limit=100")
    assert many == few
    assert len(api.get("/security/findings?limit=100")["items"]) == 46


def test_agents_and_overview_query_count_does_not_grow_with_agents(api):
    for i in range(2):
        _add_runs(_agent(api, f"budget-agent-{i}"), 1)
    agents_few, overview_few = queries(api, "/agents"), queries(api, "/overview")
    for i in range(2, 15):
        _add_runs(_agent(api, f"budget-agent-{i}"), 1)
    assert queries(api, "/agents") == agents_few
    assert queries(api, "/overview") == overview_few


def _add_deployments(ids: dict, envs: int, per_env: int) -> None:
    """Environments of this agent's workspace, each with deployments (the latest one active)."""
    from agentrel_api.core.db import session_scope, utcnow
    from agentrel_api.modules.agents.models import AgentVersion
    from agentrel_api.modules.deployments.models import Deployment, Environment

    with session_scope() as db:
        av = db.scalar(select(AgentVersion).where(AgentVersion.id == ids["version_id"]))
        base = utcnow()
        start = db.query(Environment).filter(Environment.workspace_id == av.workspace_id).count()
        for e in range(start, start + envs):
            env = Environment(
                workspace_id=av.workspace_id,
                slug=f"budget-env-{e}",
                name=f"env {e}",
                kind="test",
                target="budget-target",
                gate="none",
                position=e,
                created_by="budget@test",
            )
            db.add(env)
            db.flush()
            for i in range(per_env):
                db.add(
                    Deployment(
                        workspace_id=av.workspace_id,
                        environment_id=env.id,
                        agent_id=av.agent_id,
                        agent_version_id=av.id,
                        artifact_digest="sha256:" + "e" * 64,
                        target="budget-target",
                        adapter="docker_local",
                        config_ref="sha256:" + "c" * 64,
                        requested_by="budget@test",
                        status="HEALTHY" if i == per_env - 1 else "SUPERSEDED",
                        active=i == per_env - 1,
                        created_at=base + timedelta(seconds=e * per_env + i),
                    )
                )


def test_deployments_and_environments_query_count_does_not_grow_with_rows(api):
    """Each deployment names an agent, a version, an environment and a release: loaded one by one,
    a page of 50 cost about 150 queries."""
    ids = _agent(api, "budget-deploys")
    _add_deployments(ids, envs=2, per_env=2)
    deps_few, envs_few = queries(api, "/deployments?limit=100"), queries(api, "/environments")
    env_few = queries(api, "/environments/budget-env-0")
    _add_deployments(ids, envs=10, per_env=5)
    assert queries(api, "/deployments?limit=100") == deps_few
    assert queries(api, "/environments") == envs_few
    assert queries(api, "/environments/budget-env-5") == env_few
    listed = api.get("/environments")
    assert len(listed) == 12 and all(e["active"] and e["last"]["id"] == e["active"]["id"] for e in listed)


def test_cursor_pages_cover_every_run_once_in_order(api):
    ids = _agent(api, "budget-cursor")
    _add_runs(ids, 23)
    everything = [r["id"] for r in api.get("/evaluation-runs?limit=200")["items"]]
    seen, cursor = [], None
    while True:
        page = api.get("/evaluation-runs", params={"limit": 5, **({"cursor": cursor} if cursor else {})})
        seen += [r["id"] for r in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == everything
    assert len(seen) == 23


def test_kind_filter_keeps_only_matching_runs(api):
    ids = _agent(api, "budget-kind")
    plain = _add_runs(ids, 2)
    secure = _add_runs(ids, 3, security=True)
    got = {r["id"] for r in api.get("/evaluation-runs?kind=security")["items"]}
    assert got == {str(r) for r in secure}
    assert not got & {str(r) for r in plain}


def test_retest_filter_is_applied_before_the_limit(api):
    ids = _agent(api, "budget-retest")
    _add_runs(ids, 6, security=True)
    # None of these findings was retested: asking for "fixed" ones must return none, and
    # asking for "not_retested" with a small limit must still fill the page.
    assert api.get("/security/findings?retest=fixed&limit=2")["items"] == []
    page = api.get("/security/findings?retest=not_retested&limit=2")
    assert len(page["items"]) == 2 and page["next_cursor"]


def _add_tasks(ids: dict, specs: list[tuple[str, list[str], bool]], me: str) -> dict[str, str]:
    """One task per (name, assignees, annotated_by_me) on a fresh run; returns name -> task id."""
    from agentrel_api.core.db import session_scope
    from agentrel_api.modules.annotations.models import Annotation, AnnotationTask
    from agentrel_api.modules.evaluations.models import ScenarioExecution

    run_ids = _add_runs(ids, len(specs))
    made = {}
    with session_scope() as db:
        for run_id, (name, assignees, annotated) in zip(run_ids, specs, strict=True):
            ex = db.scalars(select(ScenarioExecution).where(ScenarioExecution.run_id == run_id)).first()
            t = AnnotationTask(
                workspace_id=ex.workspace_id,
                run_id=run_id,
                execution_id=ex.id,
                dedupe_key=f"budget:{name}",
                criterion="task_completion",
                assignees=assignees,
                created_by="budget@test",
            )
            db.add(t)
            db.flush()
            if annotated:
                db.add(Annotation(task_id=t.id, workspace_id=t.workspace_id, reviewer=me, verdict="pass"))
            made[name] = str(t.id)
    return made


def test_review_queue_mine_filter_and_query_count(api):
    me = api.get("/me")["email"]
    ids = _agent(api, "budget-review")
    tasks = _add_tasks(
        ids,
        [
            ("anyone", [], False),
            ("assigned-to-me", [me.lower(), "other@test"], False),
            ("assigned-to-other", ["other@test"], False),
            ("already-annotated", [], True),
        ],
        me,
    )
    mine = {t["id"] for t in api.get("/annotation-tasks?mine=true&limit=500")["items"]}
    assert tasks["anyone"] in mine and tasks["assigned-to-me"] in mine
    assert tasks["assigned-to-other"] not in mine and tasks["already-annotated"] not in mine

    few = queries(api, "/annotation-tasks?limit=100")
    _add_tasks(ids, [(f"more-{i}", [], False) for i in range(30)], me)
    assert queries(api, "/annotation-tasks?limit=100") == few
