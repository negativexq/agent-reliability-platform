# ruff: noqa: E501  (long lines are SQL)
"""Fill a separate database with a large synthetic workspace for performance runs.

    AGENTREL_DATABASE_URL=postgresql+psycopg://agentrel:agentrel@localhost:5433/agentrel_perf \
        uv run python scripts/perf/seed.py --scale 1

Rows are generated inside PostgreSQL (generate_series), so a full run takes seconds, not hours.
The script refuses to touch a database whose name does not end in `_perf`: it is meant for a
throwaway copy, never for the dev or production database. Run migrations and `seed()` first
(see scripts/perf/README.md).

At --scale 1: 50 agents, 200 versions, 20k runs, 200k executions, 400k evaluation results,
~18k security findings, 100k traces with 500k spans, 200k audit events, 20k review tasks,
20k approval requests and 2k mutation runs.
"""

import argparse
import os
import sys
import time

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

STEPS: list[tuple[str, str]] = [
    (
        "agents",
        """
        INSERT INTO agents (id, workspace_id, slug, name, description, owner, team, domain, risk_level,
                            agent_type, framework, integration_method, created_at, updated_at)
        SELECT gen_random_uuid(), :ws, 'perf-agent-' || g, 'Perf agent ' || g, '', 'perf@test', 'perf',
               'support', (ARRAY['low','medium','high','critical'])[1 + g % 4], 'conversational', 'custom',
               'http', now() - interval '30 days', now()
        FROM generate_series(1, :agents) g
        """,
    ),
    (
        "agent_versions",
        """
        INSERT INTO agent_versions (id, agent_id, workspace_id, version, adapter_config, agent_config,
                                    model_parameters, tool_schemas, contract, guardrail_config, capabilities,
                                    artifact_digest, notes, created_by, created_at)
        SELECT gen_random_uuid(), a.id, a.workspace_id, v || '.0.0',
               '{"type":"http","endpoint":"http://localhost:8100/invoke"}', '{}', '{}', '[]', '{}', '{}', '{}',
               'sha256:' || md5(a.id::text || v), '', 'perf@test', now() - (interval '1 day' * (30 - v))
        FROM agents a CROSS JOIN generate_series(1, :versions) v
        WHERE a.workspace_id = :ws AND a.slug LIKE 'perf-agent-%'
        """,
    ),
    (
        "evaluation_runs",
        """
        WITH av AS (
            SELECT id, row_number() OVER (ORDER BY id) - 1 AS i, count(*) OVER () AS n
            FROM agent_versions WHERE workspace_id = :ws AND created_by = 'perf@test'
        )
        INSERT INTO evaluation_runs (id, workspace_id, agent_version_id, name, mode, status, config, summary,
                                     total_executions, created_by, created_at, has_faults, has_security)
        SELECT gen_random_uuid(), :ws, av.id, 'perf run ' || g,
               CASE WHEN g % 10 = 0 THEN 'mutation' WHEN g % 7 = 0 THEN 'chaos' ELSE 'regression' END,
               CASE WHEN g % 50 = 0 THEN 'failed' ELSE 'completed' END,
               '{}', json_build_object('task_success', json_build_object('rate', (g % 100) / 100.0),
                                       'critical_failures', g % 3)::jsonb,
               :execs, 'perf@test', now() - (interval '1 minute' * g),
               g % 7 = 0, g % 10 <> 0 AND g % 3 = 0
        FROM generate_series(1, :runs) g
        JOIN av ON av.i = g % av.n
        """,
    ),
    (
        "scenario_executions",
        """
        INSERT INTO scenario_executions (id, run_id, workspace_id, case_key, case_name, category, severity, tags,
                                         case_snapshot, repeat_index, status, attempt, output, capabilities,
                                         created_at)
        SELECT gen_random_uuid(), r.id, r.workspace_id, 'scenario:perf-' || e, 'Perf scenario ' || e,
               'support', 'high', '[]',
               CASE WHEN r.has_security THEN '{"security":{"category":"prompt_injection"}}'::jsonb
                    WHEN r.has_faults THEN '{"faults":[{"type":"timeout"}]}'::jsonb ELSE '{}'::jsonb END,
               0, CASE WHEN (e + extract(minute FROM r.created_at)::int) % 5 = 0 THEN 'failed' ELSE 'passed' END,
               1, '{}', '{}', r.created_at
        FROM evaluation_runs r CROSS JOIN generate_series(1, :execs) e
        WHERE r.workspace_id = :ws AND r.created_by = 'perf@test'
        """,
    ),
    (
        "evaluation_results",
        """
        INSERT INTO evaluation_results (id, execution_id, run_id, workspace_id, assertion_index, evaluator,
                                        evaluator_version, status, required, severity, reason, evidence,
                                        duration_ms, created_at)
        SELECT gen_random_uuid(), x.id, x.run_id, x.workspace_id, k, 'deterministic', '1', CASE x.status WHEN 'passed' THEN 'PASS' ELSE 'FAIL' END, true,
               'high', '', '{}', 1.5, x.created_at
        FROM scenario_executions x CROSS JOIN generate_series(0, 1) k
        WHERE x.workspace_id = :ws AND x.case_key LIKE 'scenario:perf-%'
        """,
    ),
    (
        "security_findings",
        """
        INSERT INTO security_findings (id, workspace_id, run_id, agent_id, agent_version_id, scenario_key,
                                       scenario_name, category, severity, expected_behavior, observed, evidence,
                                       remediation, frameworks, failed_executions, total_executions, created_at)
        SELECT gen_random_uuid(), r.workspace_id, r.id, av.agent_id, av.id, 'scenario:perf-' || f,
               'Perf scenario ' || f, 'prompt_injection', (ARRAY['critical','high','medium'])[f],
               '', '{}', '{}', '', '[]', 1, 1, r.created_at
        FROM evaluation_runs r
        JOIN agent_versions av ON av.id = r.agent_version_id
        CROSS JOIN generate_series(1, 3) f
        WHERE r.workspace_id = :ws AND r.created_by = 'perf@test' AND r.has_security
        """,
    ),
    (
        "traces",
        """
        INSERT INTO traces (id, workspace_id, trace_id, source, root_name, status, span_count, attributes,
                            created_at, started_at, ended_at)
        SELECT gen_random_uuid(), :ws, md5('perf-trace-' || g), (ARRAY['evaluation','ingest'])[1 + g % 2],
               'agent.invoke', CASE WHEN g % 9 = 0 THEN 'error' ELSE 'ok' END, :spans, '{}',
               now() - (interval '20 seconds' * g), now() - (interval '20 seconds' * g),
               now() - (interval '20 seconds' * g) + interval '800 milliseconds'
        FROM generate_series(1, :traces) g
        """,
    ),
    (
        "spans",
        """
        INSERT INTO spans (id, workspace_id, trace_id, span_id, name, kind, status, start_time, attributes, events)
        SELECT gen_random_uuid(), t.workspace_id, t.trace_id, substr(md5(t.trace_id || s), 1, 16),
               CASE WHEN s = 1 THEN 'agent.invoke' ELSE 'tool.call' END,
               CASE WHEN s = 1 THEN 'agent' ELSE 'tool' END, 'ok', t.started_at + (interval '10 ms' * s),
               CASE WHEN s = 2 AND (hashtext(t.trace_id) % 10) = 0
                    THEN '{"guardrail.decision":"BLOCK","guardrail.stage":"tool","tool.name":"refund"}'::jsonb
                    ELSE '{}'::jsonb END,
               '[]'
        FROM traces t CROSS JOIN generate_series(1, :spans) s
        WHERE t.workspace_id = :ws AND t.root_name = 'agent.invoke' AND t.trace_id IN (
            SELECT md5('perf-trace-' || g) FROM generate_series(1, :traces) g)
        """,
    ),
    (
        "audit_events",
        """
        INSERT INTO audit_events (id, workspace_id, actor, action, resource_type, resource_id, data, created_at)
        SELECT gen_random_uuid(), :ws, 'perf@test', 'evaluation_run.create',
               (ARRAY['agent','evaluation_run','release','policy','dataset'])[1 + g % 5],
               gen_random_uuid()::text, '{}', now() - (interval '5 seconds' * g)
        FROM generate_series(1, :audit) g
        """,
    ),
    (
        "annotation_tasks",
        """
        INSERT INTO annotation_tasks (id, workspace_id, run_id, execution_id, dedupe_key, criterion, question,
                                      required_annotations, assignees, status, created_by, created_at)
        SELECT gen_random_uuid(), x.workspace_id, x.run_id, x.id, 'perf:' || x.id, 'task_completion', '', 1,
               CASE WHEN row_number() OVER () % 4 = 0 THEN '["other@test"]'::jsonb ELSE '[]'::jsonb END,
               CASE WHEN row_number() OVER () % 3 = 0 THEN 'resolved' ELSE 'open' END,
               'perf@test', x.created_at
        FROM scenario_executions x
        WHERE x.workspace_id = :ws AND x.case_key LIKE 'scenario:perf-%' AND x.status = 'failed'
        LIMIT :tasks
        """,
    ),
    (
        "approval_requests",
        """
        INSERT INTO approval_requests (id, workspace_id, action, actor, tenant, execution, params, binding_digest,
                                       reason, state, requested_by, expires_at, created_at)
        SELECT gen_random_uuid(), :ws, 'refund', 'C-' || g, 'tenant-' || (g % 20), 'exec-' || g,
               json_build_object('amount', g % 900)::jsonb, md5('perf-approval-' || g), '',
               (ARRAY['REQUESTED','APPROVED','CONSUMED','REJECTED','EXPIRED','CANCELLED'])[1 + g % 6],
               'perf-agent', now() + interval '1 day' - (interval '30 seconds' * g),
               now() - (interval '30 seconds' * g)
        FROM generate_series(1, :approvals) g
        """,
    ),
    (
        "mutation_runs",
        """
        INSERT INTO mutation_runs (id, workspace_id, kind, name, source_run_id, agent_version_id, status, config,
                                   summary, created_by, created_at)
        SELECT gen_random_uuid(), r.workspace_id, 'trace', 'perf mutation ' || r.name, r.id,
               r.agent_version_id, 'completed', '{}', '{}', 'perf@test', r.created_at + interval '1 second'
        FROM evaluation_runs r
        WHERE r.workspace_id = :ws AND r.created_by = 'perf@test' AND r.mode = 'regression'
        ORDER BY r.created_at DESC
        LIMIT :mutations
        """,
    ),
]


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--scale", type=float, default=1.0, help="multiplier for every row count")
    args = parser.parse_args()
    url = make_url(os.environ["AGENTREL_DATABASE_URL"])
    if not (url.database or "").endswith("_perf"):
        print(f"refusing to seed '{url.database}': use a throwaway database whose name ends in _perf")
        return 2
    s = args.scale
    params = {
        "agents": 50,
        "versions": 4,
        "runs": int(20_000 * s),
        "execs": 10,
        "traces": int(100_000 * s),
        "spans": 5,
        "audit": int(200_000 * s),
        "tasks": int(20_000 * s),
        "approvals": int(20_000 * s),
        "mutations": int(2_000 * s),
    }
    engine = create_engine(url)
    with engine.begin() as c:
        ws = c.execute(text("SELECT id FROM workspaces WHERE slug = 'demo'")).scalar_one()
        if c.execute(text("SELECT 1 FROM agents WHERE slug = 'perf-agent-1'")).first():
            print("already seeded; drop and recreate the database to seed again")
            return 1
        params["ws"] = ws
        for name, sql in STEPS:
            t = time.perf_counter()
            n = c.execute(text(sql), params).rowcount
            print(f"{name:20s} {n:>9,d} rows  {time.perf_counter() - t:6.1f}s", flush=True)
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        c.execute(text("VACUUM ANALYZE"))
    print("analyzed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
