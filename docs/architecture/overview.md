# Architecture overview

## Shape

A **modular monolith** with two process types sharing one codebase and one PostgreSQL
database (ADR-0001, ADR-0002):

![Architecture: clients talk to one API; the API and the worker share only PostgreSQL; the worker runs each execution against the agent, the tool gateway, the model proxy and the sandbox backend](../diagrams/architecture.svg)

The API and the worker never call each other: the worker claims jobs from the `jobs` table
and writes the evidence back. Drawn by [`build_diagrams.py`](../diagrams/build_diagrams.py),
which also draws the [release loop](../diagrams/release-loop.svg), the
[tool gateway](../diagrams/tool-gateway.svg), [identity](../diagrams/identity.svg), the [model proxy](../diagrams/model-proxy.svg),
[planted secrets](../diagrams/planted-secrets.svg),
[conversations at once](../diagrams/conversations.svg) and
[mutation scores per category](../diagrams/mutation-categories.svg).

## Code layout

```text
apps/api/src/agentrel_api/
  core/            config, db, auth (API keys, console sessions, roles), passwords (scrypt),
                   errors, logging, templating
  modules/
    agents/        registry + immutable versions (artifact digest)
    integrations/  AgentAdapter protocol, HTTP adapter, capabilities, SSRF guard
    datasets/      datasets, immutable versions, items, import/export
    scenarios/     scenario YAML schema, versions, suites
    evaluations/   runs, executions, results, engine, evaluators, statistics
    tracing/       traces, spans, OTLP/JSON + native ingest
    model_proxy/   what the model proxy reported: planted secrets in model requests, tool definitions
    policies/      policy-as-code schema + deterministic policy evaluation
    identity/      workspaces, members, API keys, console sessions, invites and password links
    releases/      release candidates, gate decisions, human review, signed attestations
    audit/         append-only audit events
  workers/         durable job queue + worker loop + handlers
packages/model-proxy/  proxy in front of an agent's model that looks for planted secrets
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
   When a job is given up, what it was about is told first and the job ends second, so a worker that
   dies in between leaves it to the next. A run whose last step kept failing says why, and a sweep
   every five minutes adds it up again. A test kills the worker before and after every write.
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
