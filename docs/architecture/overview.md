# Architecture overview

## Shape

A **modular monolith** with two process types sharing one codebase and one PostgreSQL
database (ADR-0001, ADR-0002):

```text
 Web UI (React)   CLI (agentrel)   External agents (OTLP/JSON ingest)
        \              |              /
         +------ FastAPI  /api/v1 ---+            API process: thin routers,
                       |                          application services, no long work
              Application services
   agents · datasets · scenarios · evaluations · tracing · policies · releases · audit
                       |
                  PostgreSQL  <---- jobs table (FOR UPDATE SKIP LOCKED, leases)
                       |
                 Worker process(es)
                       |
          Reliability engine (per scenario execution)
     adapter.invoke  ->  trace collection  ->  state snapshot  ->  evaluators
                       |
     Agent under test (HTTP)        Sandbox / mock business backend (state endpoints)
```

## Code layout

```text
apps/api/src/agentrel_api/
  core/            config, db, auth (API keys + roles), errors, logging, templating
  modules/
    agents/        registry + immutable versions (artifact digest)
    integrations/  AgentAdapter protocol, HTTP adapter, capabilities, SSRF guard
    datasets/      datasets, immutable versions, items, import/export
    scenarios/     scenario YAML schema, versions, suites
    evaluations/   runs, executions, results, engine, evaluators, statistics
    tracing/       traces, spans, OTLP/JSON + native ingest
    policies/      policy-as-code schema + deterministic policy evaluation
    releases/      release candidates, gate decisions, human review
    audit/         append-only audit events
  workers/         durable job queue + worker loop + handlers
packages/cli/      `agentrel` CLI (only depends on httpx + typer)
examples/customer-service/
  cs_demo/backend.py   mock business services (customers, orders, refunds, approvals)
  cs_demo/agent.py     deterministic customer service agent + tool gateway
```

Dependency direction inside the API: `routers -> services -> models/domain`. Domain
logic that must be deterministic and unit-testable (evaluators, policy evaluation, gate,
statistics, scenario parsing) is pure Python with no database access.

## Evaluation run lifecycle

1. `POST /evaluation-runs` validates the agent version, suite/dataset version and creates
   the run in `queued` state plus a `evaluation_run.start` job (single transaction).
2. Worker claims `start`: resolves cases (scenario versions + dataset items), pins their
   snapshots into `scenario_executions` (unique `(run, case_key, repeat_index)`), enqueues
   one `scenario_execution.run` job per execution (dedupe key per execution).
3. Worker claims each execution job. **No DB transaction is open** while the agent is
   called. The engine: reset sandbox with fixture → snapshot state → invoke each step →
   collect spans → snapshot state → run evaluators → persist spans, results and execution
   status in one short transaction guarded by the attempt number (fencing).
4. When an execution reaches a terminal state and all executions are terminal, a
   `evaluation_run.finalize` job (deduplicated) computes the summary.
5. Cancellation marks the run `cancelling`; queued executions/jobs are cancelled; the
   finalizer records `cancelled`. A cancelled/failed/incomplete run is never eligible
   for a PASS release decision.

## Release decision

`POST /releases/{id}/evaluate` loads the release candidate (agent version + artifact
digest + policy version + evaluation run ids [+ baseline run]), recomputes metrics from
persisted results, evaluates every policy rule deterministically, aggregates the decision
(BLOCK > INCONCLUSIVE > REVIEW > PASS precedence rules in `releases/gate.py`) and stores an
immutable `release_decisions` row with a canonical evidence document and its SHA-256.

## Trust boundaries

- Agent output and agent-emitted spans are *observations*, not trusted claims. State
  snapshots come from the sandbox backend, an independent source.
- Agent endpoints must be on an explicit host allowlist (SSRF guard).
- Policies and scenarios are data (safe YAML + Pydantic), never code.
- Only deployment-time code registers evaluators.
