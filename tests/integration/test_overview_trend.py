"""Fleet overview: each agent carries the pass rates of its recent runs of one suite, so the
console can draw a trend per agent. Only runs that measure the agent as written count:
finished, scored, without injected faults, not mutants. Rows are inserted directly."""

import secrets
from datetime import timedelta

import pytest
from sqlalchemy import select

pytestmark = pytest.mark.integration


def _agent(api, slug):
    a = api.post("/agents", {"slug": slug, "name": slug, "risk_level": "low", "agent_type": "conversational"})
    vs = [
        api.post(
            f"/agents/{a['id']}/versions",
            {"version": v, "adapter_config": {"endpoint": "http://localhost:8100/invoke"}},
        )
        for v in ("1.0.0", "1.1.0")
    ]
    return a["id"], [v["id"] for v in vs]


def _runs(agent_id, version_ids, rows):
    """rows: (suite slug, version index, pass rate, extra columns); oldest first."""
    from agentrel_api.core.db import session_scope, utcnow
    from agentrel_api.modules.agents.models import AgentVersion
    from agentrel_api.modules.evaluations.models import EvaluationRun
    from agentrel_api.modules.scenarios.models import TestSuite

    made = []
    with session_scope() as db:
        ws = db.scalar(select(AgentVersion.workspace_id).where(AgentVersion.id == version_ids[0]))
        suites = {}
        base = utcnow() - timedelta(hours=1)
        for i, (slug, vi, rate, extra) in enumerate(rows):
            if slug not in suites:
                s = TestSuite(
                    workspace_id=ws, slug=f"{slug}-{secrets.token_hex(3)}", name=slug, agent_id=agent_id
                )
                db.add(s)
                db.flush()
                suites[slug] = s
            run = EvaluationRun(
                workspace_id=ws,
                agent_version_id=version_ids[vi],
                suite_id=suites[slug].id,
                name=f"run {i}",
                status=extra.get("status", "completed"),
                mode=extra.get("mode", "regression"),
                has_faults=extra.get("has_faults", False),
                summary={"task_success": {"rate": rate}, "critical_failures": extra.get("critical", 0)},
                created_by="trend@test",
                created_at=base + timedelta(seconds=i),
            )
            db.add(run)
            db.flush()
            made.append(str(run.id))
        return made, {k: s.slug for k, s in suites.items()}


def _fleet_row(api, agent_id):
    return next(a for a in api.get("/overview")["fleet"] if a["id"] == agent_id)


def test_trend_follows_the_suite_of_the_latest_counted_run(api):
    agent_id, vs = _agent(api, f"trend-{secrets.token_hex(3)}")
    ids, slugs = _runs(
        agent_id,
        vs,
        [
            ("main", 0, 0.5, {}),
            ("other", 0, 0.1, {}),
            ("main", 0, 0.6, {"has_faults": True}),  # chaos: left out
            ("main", 1, 0.7, {"critical": 2}),
            ("main", 1, 0.9, {"mode": "mutation"}),  # mutant: left out
            ("main", 1, None, {}),  # not scored: left out
            ("main", 1, 0.8, {}),
            ("main", 1, 0.2, {"status": "running"}),  # not finished: left out
        ],
    )
    t = _fleet_row(api, agent_id)["trend"]
    assert t["suite"] == slugs["main"]
    assert [p["run_id"] for p in t["points"]] == [ids[0], ids[3], ids[6]]
    assert [p["pass_rate"] for p in t["points"]] == [0.5, 0.7, 0.8]
    assert [p["version"] for p in t["points"]] == ["1.0.0", "1.1.0", "1.1.0"]
    assert [p["critical_failures"] for p in t["points"]] == [0, 2, 0]


def test_trend_keeps_the_latest_twelve_and_is_empty_without_runs(api):
    agent_id, vs = _agent(api, f"trend-{secrets.token_hex(3)}")
    assert _fleet_row(api, agent_id)["trend"] is None
    ids, _ = _runs(agent_id, vs, [("main", 0, i / 20, {}) for i in range(15)])
    t = _fleet_row(api, agent_id)["trend"]
    assert [p["run_id"] for p in t["points"]] == ids[3:]
