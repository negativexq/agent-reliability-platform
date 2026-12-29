"""A key that is held to one agent (core/one_agent.py): nothing of another agent is found with it, by a
list, by an id or in a body, and what it is not made for is closed."""

import json
from uuid import UUID, uuid4

import pytest
from agentrel_api.core import one_agent
from agentrel_api.core.db import Base, session_scope, utcnow
from agentrel_api.modules.agents.models import Agent, AgentVersion
from agentrel_api.modules.datasets.models import Dataset, DatasetItem, DatasetVersion
from agentrel_api.modules.deployments.models import Deployment, Environment
from agentrel_api.modules.evaluations.models import EvaluationResult, EvaluationRun, ScenarioExecution
from agentrel_api.modules.identity.models import ApiKey
from agentrel_api.modules.mcp.server import limits
from agentrel_api.modules.monitoring.models import Finding, Incident, Monitor, OnlineEvaluation
from agentrel_api.modules.releases.models import Release, ReleaseDecision
from agentrel_api.modules.security.models import CanaryScan, SecurityFinding
from agentrel_api.modules.tracing.models import Span, Trace
from agentrel_cli.client import ApiError
from sqlalchemy import func, select, true
from sqlalchemy.orm import aliased

from tests.conftest import ADMIN, api_for
from tests.integration.test_mcp import recorded, tool

pytestmark = pytest.mark.integration
POLICY = "id: held-policy\nrisk_level: low\nquality:\n  task_success_rate: {min: 0.5}\n"

VERSION = {"adapter_config": {"type": "http", "endpoint": "http://localhost:9"}}


def _tree(api, slug: str, number: int, policy_version: str) -> dict[str, str]:
    """An agent with one of everything. All that is its own carries its slug."""
    agent = api.post("/agents", {"slug": slug, "name": slug, "risk_level": "low", "agent_type": "rag"})["id"]
    version = api.post(f"/agents/{agent}/versions", {**VERSION, "version": "1.0"})["id"]
    text = (
        f"id: {slug}-sc\nname: {slug}-sc\nagent: {slug}\nsteps: [{{user: hello}}]\n"
        "assertions: [{type: output_contains, text: hi}]\n"
    )
    scenario = api.post("/scenarios", {"yaml": text})["id"]
    suite = api.post("/test-suites", {"slug": f"{slug}-suite", "name": slug, "agent_id": agent})["id"]
    now, trace_id = utcnow(), uuid4().hex
    with session_scope() as db:
        v = db.get(AgentVersion, UUID(version))
        ws = {"workspace_id": v.workspace_id}
        by = {"created_by": f"{slug}@test"}

        def add(row):
            db.add(row)
            db.flush()
            return row

        ds = add(Dataset(**ws, slug=f"{slug}-ds", name=slug, agent_id=v.agent_id))
        dv = add(DatasetVersion(**ws, **by, dataset_id=ds.id, version=1, item_count=1, content_digest="x"))
        add(DatasetItem(**ws, dataset_version_id=dv.id, external_id=slug, input={"message": slug}))
        run = add(
            EvaluationRun(
                **ws,
                **by,
                agent_version_id=v.id,
                suite_id=UUID(suite),
                name=f"{slug} run",
                status="completed",
                has_security=True,
                total_executions=1,
            )
        )
        ex = add(
            ScenarioExecution(
                **ws,
                run_id=run.id,
                case_key=f"scenario:{slug}-sc",
                case_name=slug,
                case_snapshot={"security": {"category": "prompt_injection"}},
                status="failed",
                trace_id=trace_id,
            )
        )
        add(
            EvaluationResult(
                **ws,
                run_id=run.id,
                execution_id=ex.id,
                assertion_index=0,
                evaluator="output_contains",
                evaluator_version="1",
                status="FAIL",
                severity="critical",
                reason=slug,
            )
        )
        add(CanaryScan(**ws, **by, run_id=run.id, sources=[slug], lines=1))
        common = {"agent_id": v.agent_id, "severity": "critical"}
        sec = {"run_id": run.id, "agent_version_id": v.id, "category": "prompt_injection"}
        add(SecurityFinding(**ws, **common, **sec, scenario_key=f"scenario:{slug}"))
        add(
            Trace(
                **ws,
                trace_id=trace_id,
                source="ingest",
                agent_version_id=v.id,
                root_name=slug,
                started_at=now,
                span_count=1,
                session_id=f"{slug}-session",
            )
        )
        add(Span(**ws, trace_id=trace_id, span_id="a" * 16, name=f"{slug}_tool", kind="tool", start_time=now))
        watch = {"agent_id": v.agent_id, "sample_rate": 1, "assertions": []}
        mon = add(Monitor(**ws, **by, **watch, slug=f"{slug}-m", name=slug))
        check = add(
            OnlineEvaluation(
                **ws,
                monitor_id=mon.id,
                monitor_version=1,
                trace_id=trace_id,
                agent_version_id=v.id,
                status="failed",
                checks=[],
            )
        )
        inc = add(Incident(**ws, **common, number=number, title=slug, opened_at=now))
        seen = {"first_seen_at": now, "last_seen_at": now, "trace_ids": [trace_id]}
        what = {"kind": "failure", "key": "k", "title": slug}
        found = add(Finding(**ws, **common, **seen, **what, monitor_id=mon.id, incident_id=inc.id))
        rel = add(
            Release(
                **ws,
                **by,
                name=slug,
                agent_version_id=v.id,
                artifact_digest="sha256:" + "a" * 64,
                policy_version_id=UUID(policy_version),
                evaluation_run_ids=[str(run.id)],
            )
        )
        decided = {"decision": "BLOCK", "reason": slug, "rule_results": [], "evidence": {}}
        add(ReleaseDecision(**ws, **by, release_id=rel.id, evidence_digest="x", **decided))
        env = add(Environment(**ws, **by, slug=f"env-{number}", name="e", kind="test", target="docker"))
        dep = add(
            Deployment(
                **ws,
                environment_id=env.id,
                agent_id=v.agent_id,
                agent_version_id=v.id,
                release_id=rel.id,
                artifact_digest="sha256:" + "a" * 64,
                target="docker",
                adapter="docker",
                config_ref="x",
                requested_by=f"{slug}@test",
            )
        )
        return {
            "agent_id": agent,
            "version_id": version,
            "scenario_id": scenario,
            "suite_id": suite,
            "dataset_id": str(ds.id),
            "dataset_version_id": str(dv.id),
            "run_id": str(run.id),
            "execution_id": str(ex.id),
            "trace_id": trace_id,
            "ref": str(mon.id),
            "evaluation_id": str(check.id),
            "key": str(inc.id),
            "finding_id": str(found.id),
            "release_id": str(rel.id),
            "dep_id": str(dep.id),
        }


@pytest.fixture
def two(api):
    limits.hits.clear()
    policy = api.post("/policies", {"yaml": POLICY})["latest"]["id"]
    mine, other = _tree(api, "mine", 1, policy), _tree(api, "zother", 2, policy)
    return {**mine, "policy": policy}, other


def _key(api, use="read", **kw):
    return api.post("/api-keys", {"name": "k", "use": use, "agent": "mine", **kw})["key"]


def _ask(client, key, method, path, body=None):
    h = {"Authorization": f"Bearer {key}"}
    return client.request(method, f"/api/v1{path}", headers=h, json=body)


def _filled(path: str, ids: dict[str, str]) -> str:
    if path.startswith("/dataset-versions/"):
        ids = {**ids, "version_id": ids["dataset_version_id"]}
    for name, value in ids.items():
        path = path.replace(f"{{{name}}}", value)
    return path


GETS = sorted(path for method, path in one_agent.ROUTES if method == "GET")
LISTS = {
    "/agents",
    "/scenarios",
    "/test-suites",
    "/datasets",
    "/evaluation-runs",
    "/security/findings",
    "/releases",
    "/deployments",
    "/traces",
    "/monitors",
    "/findings",
    "/incidents",
}


def test_no_route_shows_anything_of_another_agent(client, api, two):
    """Each route the key works on, by the other agent's ids and as a list."""
    mine, other = two
    read, wide = _key(api), api.post("/api-keys", {"name": "w", "use": "read"})["key"]
    leaks = {"zother", *other.values()}
    for path in GETS:
        if path == "/compare/runs":
            asked = [f"{path}?baseline={mine['run_id']}&candidate={other['run_id']}"]
            asked.append(f"{path}?baseline={other['run_id']}&candidate={other['run_id']}")
        elif path == "/online-evaluations":
            assert _ask(client, read, "GET", f"{path}?trace_id={other['trace_id']}").json()["items"] == []
            assert _ask(client, wide, "GET", f"{path}?trace_id={other['trace_id']}").json()["items"]
            continue
        elif "{" in path and path != "/policies/{policy_id}":
            asked = [_filled(path, other)]
        else:
            continue
        for url in asked:
            r = _ask(client, read, "GET", url)
            assert r.status_code == 404, (url, r.status_code, r.text[:200])
            assert not any(x in r.text for x in leaks if x not in url), url
    for path in LISTS:
        r, all_ = _ask(client, read, "GET", path), _ask(client, wide, "GET", path)
        assert r.status_code == 200, (path, r.text)
        assert "mine" in r.text and not any(x in r.text for x in leaks), path
        assert "zother" in all_.text, path  # and there was something to see
        if isinstance(r.json(), dict) and "total" in r.json():
            assert (r.json()["total"], all_.json()["total"]) == (1, 2), path
    assert set(p for p in GETS if "{" not in p) - LISTS == {
        "/me",
        "/workspace",
        "/evaluators",
        "/policies",
        "/attestation-keys",
        "/compare/runs",
        "/online-evaluations",
    }


@pytest.mark.parametrize(
    "query",
    [
        "/traces?agent=zother",
        "/traces?tool=zother_tool",
        "/traces?q=zother",
        "/traces?sort=slowest",
        "/traces?session_id=zother-session",
        "/findings?agent=zother",
        "/findings?status=live",
        "/incidents?agent=zother",
        "/evaluation-runs?agent_id={agent_id}",
        "/evaluation-runs?kind=security",
        "/evaluation-runs?agent_version_id={version_id}",
        "/evaluation-runs?offset=1",
        "/releases?agent_id={agent_id}",
        "/deployments?release_id={release_id}",
        "/security/findings?run_id={run_id}",
        "/security/findings?retest=open",
        "/agents?archived=true",
    ],
)
def test_no_filter_gets_around_it(client, api, two, query):
    _, other = two
    url = _filled(query, other)
    r = _ask(client, _key(api), "GET", url)
    assert r.status_code == 200, r.text
    assert not any(x in r.text for x in ("zother", *other.values()) if x not in url)


def test_its_own_agent_is_shown_whole(client, api, two):
    mine, _ = two
    key = _key(api)
    wide = api.post("/api-keys", {"name": "w", "use": "read"})["key"]
    for path in GETS:
        if "{" not in path or path in ("/policies/{policy_id}", "/releases/{release_id}/attestation"):
            continue
        a, b = (_ask(client, k, "GET", _filled(path, mine)) for k in (key, wide))
        if "regression-draft" in path:  # there is nothing to replay in these traces
            assert a.status_code == b.status_code, path
        else:
            assert a.json() == b.json(), path
            assert a.status_code == 200, (path, a.text)


def test_what_a_pipeline_sends_may_not_name_another_agent(client, api, two):
    mine, other = two
    key = _key(api, "ci")
    before = [len(api.get(p)) for p in ("/releases",)] + [api.get("/evaluation-runs")["total"]]
    for body in (
        {"agent_version_id": other["version_id"], "suite_id": mine["suite_id"]},
        {"agent_version_id": mine["version_id"], "suite_id": other["suite_id"]},
        {"agent_version_id": mine["version_id"], "dataset_version_id": other["dataset_version_id"]},
    ):
        assert _ask(client, key, "POST", "/evaluation-runs", body).status_code == 404, body
    good = {
        "agent_version_id": mine["version_id"],
        "policy_version_id": mine["policy"],
        "evaluation_run_ids": [mine["run_id"]],
    }
    for change in (
        {"agent_version_id": other["version_id"]},
        {"evaluation_run_ids": [other["run_id"]]},
        {"evaluation_run_ids": [mine["run_id"], other["run_id"]]},
        {"baseline_run_id": other["run_id"]},
    ):
        assert _ask(client, key, "POST", "/releases", {**good, **change}).status_code == 404, change
    for path, body in (
        ("/agents/{agent_id}/versions", {**VERSION, "version": "9"}),
        ("/agent-versions/{version_id}/health", None),
        ("/evaluation-runs/{run_id}/cancel", None),
        ("/evaluation-runs/{run_id}/canary-scans", {"sources": ["x"], "lines": 1, "found": []}),
        ("/releases/{release_id}/evaluate", None),
    ):
        assert _ask(client, key, "POST", _filled(path, other), body).status_code == 404, path
    assert [len(api.get(p)) for p in ("/releases",)] + [api.get("/evaluation-runs")["total"]] == before
    assert len(api.get(f"/agents/{other['agent_id']}")["versions"]) == 1


def test_a_pipeline_runs_and_asks_the_gate_for_its_agent(client, api, two):
    mine, _ = two
    key = _key(api, "ci")
    v = _ask(client, key, "POST", f"/agents/{mine['agent_id']}/versions", {**VERSION, "version": "2.0"})
    assert v.status_code == 201, v.text
    draft = {"agent_version_id": v.json()["id"], "dataset_version_id": mine["dataset_version_id"]}
    r = _ask(client, key, "POST", "/evaluation-runs", draft)
    assert r.status_code == 422 and "none of the 1 item" in r.text  # it was found, and has nothing to check
    draft = {"agent_version_id": v.json()["id"], "suite_id": mine["suite_id"]}
    assert _ask(client, key, "POST", "/evaluation-runs", draft).status_code == 202
    body = {
        "agent_version_id": mine["version_id"],
        "policy_version_id": mine["policy"],
        "evaluation_run_ids": [mine["run_id"]],
    }
    rel = _ask(client, key, "POST", "/releases", body)
    assert rel.status_code == 201, rel.text
    url = f"/releases/{rel.json()['id']}"
    mine_says = _ask(client, key, "POST", f"{url}/evaluate")
    assert mine_says.status_code == 200, mine_says.text
    everyones = api.post(f"{url}/evaluate")
    for k in ("decision", "reason", "rule_results"):
        assert mine_says.json()[k] == everyones[k]


def test_the_command_line_works_with_it(client, api, two):
    """What `agentrel test run` and `agentrel gate` look up, by name, before they send anything."""
    cli = api_for(client, _key(api, "ci"))
    assert cli.agent_version("mine", "1.0")["id"] == two[0]["version_id"]
    assert cli.by_slug("/test-suites", "mine-suite", "suite")["id"] == two[0]["suite_id"]
    assert cli.by_slug("/datasets", "mine-ds", "dataset")["latest_version"]["id"]
    assert cli.by_slug("/policies", "held-policy", "policy")["latest"]["id"] == two[0]["policy"]
    with pytest.raises(ApiError, match="not found"):
        cli.agent_version("zother", "1.0")
    with pytest.raises(ApiError, match="held to one agent"):
        cli.post("/policies", {"yaml": POLICY})


def test_the_decision_is_the_same_when_the_key_cannot_see_all_of_it(client, api, two):
    """Somebody with a wider key ran the agent against another agent's suite. The gate looks at that suite,
    and it must not decide differently because this key may not."""
    mine, other = two
    with session_scope() as db:
        db.get(EvaluationRun, UUID(mine["run_id"])).suite_id = UUID(other["suite_id"])
    key, url = _key(api, "ci"), f"/releases/{mine['release_id']}/evaluate"
    a, b = _ask(client, key, "POST", url).json(), api.post(url)
    assert (a["decision"], a["rule_results"]) == (b["decision"], b["rule_results"])
    # and the session is held again for what follows in the same request
    with session_scope() as db:
        one_agent.hold(db, UUID(mine["agent_id"]))
        with one_agent.seeing_all(db):
            assert len(db.scalars(select(EvaluationRun)).all()) == 2
        assert len(db.scalars(select(EvaluationRun)).all()) == 1


def test_everything_else_is_closed(client, api, two):
    """Every route of the API that is not on the list, whatever its method."""
    from agentrel_api.main import app

    routes = set()

    def walk(rs):
        for r in rs:
            if hasattr(r, "methods"):
                routes.update((m, r.path) for m in r.methods - {"HEAD"})
            elif hasattr(r, "original_router"):
                walk(r.original_router.routes)

    walk(app.routes)
    assert routes >= one_agent.ROUTES  # no route on the list that is not there
    # nothing that sets what the agent is measured by, and nothing that ships it
    assert {p for m, p in one_agent.ROUTES if m != "GET"} == {
        "/agents/{agent_id}/versions",
        "/agent-versions/{version_id}/health",
        "/scenarios/validate",
        "/evaluation-runs",
        "/evaluation-runs/{run_id}/cancel",
        "/evaluation-runs/{run_id}/canary-scans",
        "/releases",
        "/releases/{release_id}/evaluate",
    }
    key = _key(api, "ci")
    without_key = ("/auth/", "/api/", "/docs", "/redoc", "/health")
    closed = [(m, p) for m, p in sorted(routes - one_agent.ROUTES) if not p.startswith(without_key)]
    assert len(closed) > 120
    for method, path in closed:
        url = path.replace("{case_key:path}", "x")
        for name in {part for part in url.split("/") if part.startswith("{")}:
            url = url.replace(name, str(uuid4()))
        r = _ask(client, key, method, url, {} if method in ("POST", "PUT", "PATCH") else None)
        assert r.status_code == 403, (method, path, r.status_code)
    for method, path in (("POST", "/auth/session"), ("GET", "/auth/sessions")):
        assert _ask(client, key, method, path).status_code == 403, path
    # `read` changes nothing
    assert _ask(client, _key(api), "POST", "/evaluation-runs", {}).status_code == 403


def test_the_condition_follows_a_table_under_another_name_and_a_cached_statement(two):
    """Two keys ask the same questions one after the other. Each gets its own rows, also where the
    statement is already compiled, where a table is joined under other names, and where it is there twice."""
    a, b = (UUID(x["agent_id"]) for x in two)
    run, version, trace, span = (aliased(x) for x in (EvaluationRun, AgentVersion, Trace, Span))
    asked = (
        select(run.name),
        select(Span.name),
        select(EvaluationRun.name).join(run, run.id == EvaluationRun.id),
        select(run.name).join(EvaluationRun, true()),  # each row with each row of the same table
        select(EvaluationRun.name).join(run, true()),
        select(AgentVersion.id, run.name).join(run, true()),
        select(Finding.title).outerjoin(run, true()),
        select(run.name).where(run.agent_version_id.in_(select(version.id))),
        select(span.name).join(trace, trace.trace_id == span.trace_id),
        select(func.count(), func.min(run.name)).select_from(run),
        select(func.max(func.concat("mine", EvaluationRun.name))).select_from(EvaluationRun),
    )
    for _ in range(3):
        for agent, slug, other in ((a, "mine", "zother"), (b, "zother", "mine ")):
            with session_scope() as db:
                one_agent.hold(db, agent)
                for q in asked:
                    rows = [str(tuple(r)) for r in db.execute(q)]
                    assert len(rows) == 1 and slug in rows[0] and other not in rows[0], (q, rows)
                assert db.get(Agent, a if agent == b else b) is None and db.get(Agent, agent).slug == slug


def test_every_table_is_the_agents_or_said_to_be_nobodys():
    """A table that is added later has to be put somewhere, or this fails."""
    names = {m.class_.__name__: m.class_ for m in Base.registry.mappers}
    placed = [one_agent.OF_THE_WORKSPACE, one_agent.NEVER, set(one_agent.THROUGH), {"Agent", "Span"}]
    own = {n for n, c in names.items() if "agent_id" in c.__table__.c}
    said = set().union(*placed)
    assert set(names) - said - own == set() and said <= set(names)
    for n in one_agent.OF_THE_WORKSPACE:  # what names an agent, also by its version, is not the workspace's
        assert not {"agent_id", "agent_version_id"} & set(names[n].__table__.c.keys()), n
    assert own - one_agent.OR_NOBODYS >= {"Finding", "Incident", "Monitor", "Gateway"}


def test_tests_that_name_no_agent_are_everybodys(client, api, two):
    api.post("/test-suites", {"slug": "shared", "name": "shared"})
    got = [s["slug"] for s in _ask(client, _key(api), "GET", "/test-suites").json()]
    assert sorted(got) == ["mine-suite", "shared"]


def test_over_mcp_it_is_held_too(client, api, two):
    mine, other = two
    for use in ("mcp:read", "read"):
        key = _key(api, use)
        assert not tool(client, "whoami", key=key)[0]
        err, text = tool(client, "list_agents", key=key)
        assert not err and [a["slug"] for a in recorded(text)] == ["mine"]
        err, text = tool(client, "get_trace", key=key, trace_id=other["trace_id"])
        assert err and "zother" not in text
    assert _ask(client, _key(api, "mcp:read"), "GET", "/agents").status_code == 403


@pytest.mark.parametrize(
    ("body", "why"),
    [
        ({"use": "api"}, "can be held to one agent"),
        ({"use": "full"}, "can be held to one agent"),
        ({"use": "mcp:write"}, "can be held to one agent"),
        ({"use": None}, "can be held to one agent"),
        ({"use": None, "telemetry_agent": "mine"}, "can be held to one agent"),
        ({"use": None, "model_proxy_agent": "mine"}, "can be held to one agent"),
        ({"agent": ""}, "at least 1 character"),
        ({"agent": "nobody"}, "not found"),
    ],
)
def test_a_key_that_would_not_be_held_is_not_made(client, two, api, body, why):
    body = {"name": "k", "use": "read", "agent": "mine", **body}
    r = client.post("/api/v1/api-keys", headers={"Authorization": f"Bearer {ADMIN}"}, json=body)
    assert r.status_code in (404, 422) and why in r.text


def test_the_key_says_whose_it_is(client, api, two):
    mine, _ = two
    key = _key(api, "ci")
    me = _ask(client, key, "GET", "/me").json()
    assert (me["use"], me["agent_id"], me["role"]) == ("ci", mine["agent_id"], "engineer")
    row = next(k for k in api.get("/api-keys") if k["agent"])
    assert (row["use"], row["full"], row["agent"]["slug"]) == ("ci", False, "mine")
    with session_scope() as db:
        scopes = db.scalar(select(ApiKey.scopes).where(ApiKey.id == UUID(row["id"])))
    assert scopes == ["ci", f"agent:{mine['agent_id']}"]
    said = next(e for e in api.get("/audit-events")["items"] if e["action"] == "api_key.create")
    assert (said["data"]["use"], said["data"]["agent"]) == ("ci", "mine")
    assert json.dumps(me).count("zother") == 0
