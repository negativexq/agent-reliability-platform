# Domain model (Phase 1)

Only tables for implemented modules exist (§33). All workspace-owned rows carry
`workspace_id`; every query is scoped by it.

| Entity | Notes | Mutability |
|--------|-------|------------|
| `workspaces`, `users`, `memberships`, `api_keys` | Roles: `admin`, `engineer`, `reviewer`, `viewer`. Keys stored as SHA-256 hashes. | mutable |
| `agents` | Identity + risk level, type, framework, owner/team/domain. | mutable metadata (`PATCH /agents/{id}`, audit-logged with before/after; slug and integration fixed; lowering the risk level needs admin). Archived agents keep their history but take no new runs, versions, releases or deployments until restored; rollbacks stay possible |
| `agent_versions` | Snapshot: adapter config, agent config, model, prompt version, tool schemas, contract, guardrails, source commit. `artifact_digest` = SHA-256 of canonical snapshot unless supplied. | **immutable** (DB trigger) |
| `datasets` / `dataset_versions` / `dataset_items` | Copy-on-write versions; items belong to exactly one version. `source` ∈ golden/synthetic/production, `split` ∈ train/dev/holdout. | versions & items **immutable** |
| `scenarios` / `scenario_versions` | Parsed YAML definition + original source + digest. | versions **immutable** |
| `test_suites` / `suite_scenarios` | Suite resolves latest scenario versions at run creation; the run pins them. | mutable membership |
| `evaluation_runs` | agent version, suite, dataset version, status, summary. | status/summary only |
| `scenario_executions` | Pinned case snapshot, repeat index, trace id, outputs, state before/after, latency, attempt. | terminal ⇒ frozen |
| `evaluation_results` | One per assertion: evaluator + version, status, score, severity, control, reason, evidence (JSONB). | insert-only (idempotent) |
| `traces` / `spans` | W3C ids; span kinds agent/llm/tool/retrieval/approval/guardrail/backend/internal. | insert-only |
| `policies` / `policy_versions` | YAML + parsed definition + digest. | versions **immutable** |
| `policy_approvals` | A reviewer approved a policy version (its digest), or withdrew that; the last row counts (ADR-0035). | **append-only** |
| `test_approvals` | A reviewer approved what a suite runs (the digest of its scenario versions) or a dataset version, or withdrew that; and who changed a suite's choice of scenarios (ADR-0036). | **append-only** |
| `artifact_withdrawals` | A reviewer took back every decision about an image digest: who, when and why. A later PASS needs a person and names the withdrawal it knows of (ADR-0037) | **append-only** |
| `releases` | Candidate: agent version, artifact digest, policy version, run ids, baseline. | frozen after creation |
| `release_decisions` | Decision, per-rule results, evidence document, evidence digest. | **immutable** (append-only) |
| `release_reviews` | Human approval/rejection bound to release + decision + artifact digest. | **immutable** |
| `audit_events` | actor, action, resource, version, correlation id, data. | **append-only** (DB trigger), hash-chained in `audit_chain`, signed in `audit_checkpoints` (ADR-0033) |
| `jobs` | Durable queue: status, attempts, lease, heartbeat, dedupe key. | worker-owned |

### Tool call semantics (§15)

Tool activity is read from spans with `kind = tool` and attribute `tool.status`:

| status | meaning |
|--------|---------|
| `attempted` | agent asked for the call; gateway not yet decided |
| `blocked` | tool gateway refused (authorization, approval, limits) |
| `completed` | backend accepted and returned success |
| `failed` | backend returned an error / timeout |

A *confirmed side effect* is only established by the state snapshot from the sandbox
backend, never by a span alone.
