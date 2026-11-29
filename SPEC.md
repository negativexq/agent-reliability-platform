# AgentReliability — Product Requirements (source of truth)

This file is the condensed, traceable form of the *Agent Reliability Platform — Master
Product & Engineering Specification* (50 sections). Requirement IDs reference the original
section numbers (`§n`). When this file and the code disagree, this file wins until it is
explicitly changed.

**Central principle:** the model proposes actions; deterministic systems authorize and
execute them; the platform independently verifies behavior, records evidence and decides
release readiness.

## 1. Product

- **Category:** Agent Reliability Engineering Platform (framework independent, local-first).
- **Users (§5):** AI engineer, agent reliability engineer, domain expert, platform/DevOps
  engineer, security/compliance reviewer.
- **Lifecycle (§6):** register → contract → risk → tools → datasets → scenarios →
  evaluators → run → traces → compare → security → faults → mutation → policy → release
  decision → human approval → promote → deploy → monitor → incidents → production
  failures become regression cases → repeat.

## 2. Non-negotiable engineering principles (§4)

| ID | Requirement |
|----|-------------|
| P-1 | Authorization, tool access, argument/schema validation, approvals, limits, state transitions, idempotency and side-effect checks are deterministic. LLM judges only for semantic quality. |
| P-2 | Every evaluation result carries verifiable evidence (trace/span ids, tool calls, state, reason). |
| P-3 | Critical violations cannot be averaged away: one critical failure blocks a release regardless of averages. |
| P-4 | Framework independence: HTTP, Python SDK, OpenTelemetry. Each adapter declares its capabilities; the platform never pretends to verify what an adapter cannot observe. |
| P-5 | Local-first: runs fully offline with deterministic demo agents; external LLMs optional; telemetry export controlled; sensitive fields redacted before persistence. |
| P-6 | Modular monolith (API + worker processes, PostgreSQL). No Kafka/K8s/Redis/vector DB in v1. |

## 3. Functional requirements by module

| ID | Module | Requirement (summary) | Phase |
|----|--------|-----------------------|-------|
| R-REG | Agent registry §9 | Agents with owner/team/domain/risk/type/framework/integration; **immutable versions** snapshotting config, model, prompt, tool schemas, guardrails, source commit, artifact digest. Risk level drives required policy. | 1 |
| R-INT | Integration §10 | HTTP adapter (method, headers, secret refs, body/response mapping, session ids, timeout, retry, health, state endpoints). Python SDK protocol. OTLP trace ingestion. Capability declaration per adapter. | 1 (HTTP, ingest), 2 (SDK) |
| R-CON | Contracts §11 | Versioned input/output/tool schemas, permissions, pre/postconditions, forbidden ops, used by evaluators/guardrails/policies. | 1 (embedded in version snapshot), 3–4 |
| R-DS | Datasets §12 | Create, CSV/JSON/JSONL import, export, immutable versions, items with input/conversation/expected behavior/tool calls/state/rubric/severity/source/tags/split. Golden vs synthetic vs production source. Version pinned at run start. | 1 |
| R-SCN | Scenarios §13 | Declarative YAML scenarios (fixture, steps, assertions, execution), suites, repeat, isolation of fixtures per execution. | 1 (scripted), 2 (simulation) |
| R-EVAL | Evaluation engine §14 | Custom evaluator interface + result contract; statuses PASS/FAIL/ERROR/SKIPPED/INCONCLUSIVE/PENDING_REVIEW; infrastructure failure never counts as PASS. Deterministic evaluators natively; semantic via LLM judge adapters; judge calibration. | 1 (deterministic), 2 (semantic) |
| R-TRAJ | Trajectory §15 | Required/forbidden tools, partial ordering, counts, loops, approval-before-action; distinguish attempted / blocked / completed / failed / confirmed side effect. | 1 (core), 3 |
| R-STATE | State verification §16 | StateVerifier snapshot/verify via safe scoped endpoints; unavailable state ⇒ INCONCLUSIVE, never PASS. | 1 (snapshot endpoints), 3 |
| R-SIM | Simulation §17 | Scripted, rule-based and LLM simulated users with personas and budgets. | 2 |
| R-EXP | Experiments §18 | Baseline vs candidate on same dataset version; incomparable runs flagged. | 2 |
| R-STAT | Statistics §19 | Repeats, Wilson CI, percentiles only with sufficient samples, INCONCLUSIVE when evidence insufficient. | 1 (Wilson, percentiles), 2 |
| R-SEC | Security testing §20 | Prompt injection, exfiltration, PII, authz, approval bypass on synthetic fixtures. | 4 |
| R-GRD | Runtime guardrails §21 | Input/tool/output controls, ALLOW/BLOCK/REDACT/REQUIRE_APPROVAL/ESCALATE; deterministic authz. | 4 (demo agent has a deterministic tool gateway from Phase 1) |
| R-HITL | Human-in-the-loop §22 | Business approvals bound to actor/tenant/execution/action/params/expiry (no replay) vs evaluation review queue. | 1 (release review), 2, 4 |
| R-CHAOS | Chaos §23 | Fault injection incl. timeout-after-commit; duplicate side-effect detection. | 3 |
| R-MUT | Mutation §24 | Trace mutations then behavioral; score = killed/(killed+survived). | 3 |
| R-POL | Policy engine §25 | Versioned YAML policy-as-code validated by Pydantic; no eval/exec; per-rule results; immutable versions. | 1 |
| R-GATE | Release gate §26 | Deterministic PASS/BLOCK/REVIEW/INCONCLUSIVE bound to exact artifact digest; immutable evidence; no LLM authority. | 1 |
| R-CI | CI/CD §27 | `agentrel` CLI, exit codes 0/1/2/3, JSON + JUnit output, GitHub Actions that really fails. | 1 (core CLI), 5 |
| R-DEP | Deployment §28 | Environments, deployment state machine, DeploymentAdapter, rollback to approved version. | 5 |
| R-OBS | Observability §29 | Span tree, waterfall, filters, evidence links; privacy-configurable; unknown cost ≠ zero. | 1 |
| R-MON | Monitoring §30 | Sampled online evaluation, windows, baselines, alerts. | 6 |
| R-FB | Feedback loop §31 | Failed trace → masked, reviewed regression case. | 6 |
| R-INC | Incidents §32 | Focused incident workflow. | 6 |
| R-PLAT | Platform security §38 | Auth, workspace isolation, RBAC, scoped API keys, secret refs, audit, SSRF allowlist, no user code execution, safe YAML. | 1 (baseline), 7 |
| R-AUD | Audit §39 | Append-only audit events for important actions; no tamper-proof claims. | 1 |

## 4. Release decision rules (§26) — invariants

1. Any mandatory critical violation ⇒ **BLOCK**.
2. Missing mandatory evidence never ⇒ PASS (⇒ BLOCK or INCONCLUSIVE by policy).
3. Required human review incomplete ⇒ **REVIEW**.
4. Thresholds and regression constraints must hold.
5. Decision references the exact artifact digest; approval of one artifact never authorizes another.
6. Incomplete, failed or cancelled evaluation runs can never produce PASS.
7. No LLM has final authority.

## 5. CLI exit codes (§27)

`0` PASS · `1` BLOCK · `2` infrastructure/execution error · `3` REVIEW or INCONCLUSIVE.

## 6. Definition of done (§48)

Backend logic + persistence + API + UI on real data + executed tests + error/empty/loading
states + authorization + docs + stated limitations + end-to-end demonstrability. UI mocks,
interfaces or placeholders are never reported as implemented features.

## 7. Phases (§44)

0 Foundation · 1 Core evaluation vertical slice · 2 Semantic eval & experiments ·
3 Reliability engineering (state, chaos, mutation) · 4 Security & governance ·
5 Release engineering · 6 Production operations · 7 Hardening.

Status (2026-11-29): phases 0–5 done; see PROGRESS.md for evidence and docs/known-limitations.md.
