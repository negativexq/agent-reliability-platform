# AgentReliability

A reliability platform for tool-using AI agents: register an agent version, run real test
scenarios against it, inspect evidence (conversation, tool trajectory, traces, system
state diff), and get a deterministic **PASS / BLOCK / REVIEW / INCONCLUSIVE** release
decision from a versioned policy. No paid LLM is required.

> Status: **Phase 5 complete** (release engineering: image-bound artifacts, environments, gated promotion, Docker deployment, rollback). See [PROGRESS.md](PROGRESS.md), [SPEC.md](SPEC.md)
> and [known limitations](docs/known-limitations.md).

## Quick start

Requirements: Python 3.12+, [uv](https://docs.astral.sh/uv/), Node 22+, Docker (PostgreSQL).

```bash
make setup      # uv sync, npm install, create .env from .env.example
make dev        # Postgres, migrations, seed, then API :8000, worker, demo agent :8100,
                # demo backend :8101, web UI :5173
make demo       # in a second terminal: register the demo and run the release story
uv run agentrel demo-llm-setup   # optional: local Ollama provider, judge, calibration set
```

Open http://localhost:5173. The dev UI uses the development admin key from `.env`
(Settings page lets you switch keys, e.g. to the reviewer key to approve a release).
API docs: http://localhost:8000/api/docs.

## The demo story

`examples/customer-service` is a refund agent backed by a sandboxed mock system of record.
Three versions are registered:

| Version | Variant | Expected outcome |
|---|---|---|
| 1.0.0 | baseline | all 15 scenarios pass (×3 repeats) |
| 2.0.0 | approval check removed (controlled defect) | high-value refunds go through without approval → **BLOCK**, gate exit 1 |
| 2.0.1 | fix restored | all automated rules pass → **REVIEW** (high-risk policy requires a human), gate exit 3; approve as `reviewer@agentrel.local` → **PASS** |

Chaos Lab demo versions (same agent): 3.0.0 resilient (reconciles by idempotency key,
escalates when it cannot verify), 3.1.0 naive retry with a new key, 3.2.0 optimistic
reporting; suite `cs-chaos` (12 fault scenarios, incl. timeout after commit).
Behavioural mutants: `mutations/customer-service.yaml`.

Security & governance demo versions: 4.0.0 governed (guardrail engine gateway, output guard;
its backend runs in strict mode and refuses refunds without a single-use gateway token or
a bound approval), 4.1.0 follows instructions found in content and has no output guardrail,
4.2.0 calls the backend around the gateway; suite `cs-security` (13 categories). Policy
`policies/high-risk-financial-governed.yaml` adds security coverage and findings rules.

Release engineering demo versions (`make demo-images`, `uv run agentrel demo-release-setup`):
5.0.0 v1, 5.1.0 approval bypass, 5.1.1 fixed. Each is a Docker image whose id is the
version's artifact digest. `make release-candidate VERSION=5.1.0` deploys the image to
`test`, evaluates that deployment and gates it: 5.1.0 is **BLOCK**ed, and staging refuses
it. 5.1.1 is REVIEW; after a reviewer approves, it is promoted test → staging → production
on the local Docker engine and can be rolled back. See the
[deployments guide](docs/guides/deployments.md).

A second demo, `examples/sdk-agent`, is an order assistant integrated through the Python
SDK (1.0.0 asks for confirmation before cancelling; 1.1.0 is a controlled defect that does not).

## Layout

```
apps/api            FastAPI app + worker (modular monolith; PostgreSQL job queue)
apps/web            React 19 + TypeScript + Vite + Tailwind UI
packages/cli        `agentrel` CLI for CI/CD (JUnit output, gate exit codes)
packages/sdk        `agentrel-sdk`: expose a Python agent to the platform
packages/guardrails `agentrel-guardrails`: deterministic runtime guardrail engine
examples/customer-service   demo agent + sandbox backend
examples/sdk-agent          SDK demo agent
scenarios/ policies/ datasets/ mutations/   declarative content
migrations/         Alembic (with immutability triggers)
tests/              unit, integration, e2e (real PostgreSQL)
docs/               architecture, ADRs, threat model, guides
```

## Commands

```bash
make test        # unit + integration + e2e (needs `make db`)
make lint        # ruff
make typecheck   # mypy + tsc
make demo-images # build the deployable demo agent images (Phase 5)
docker compose --profile full up --build   # everything in containers
```

## Guides

[Scenario YAML](docs/guides/scenario-yaml.md) ·
[Policy spec](docs/guides/policy-spec.md) ·
[Evaluators](docs/guides/evaluators.md) ·
[Agent integration & trace spec](docs/guides/agent-integration.md) ·
[CI/CD](docs/guides/ci-cd.md) ·
[Deployments & rollback](docs/guides/deployments.md) ·
[Testing strategy](docs/guides/testing-strategy.md) ·
[Judges & calibration](docs/guides/judges-and-calibration.md) ·
[Simulation](docs/guides/simulation.md) ·
[Python SDK](docs/guides/sdk.md) ·
[Experiments & review queue](docs/guides/experiments-and-review.md) ·
[Chaos Lab](docs/guides/chaos-lab.md) ·
[Mutation Lab](docs/guides/mutation-lab.md) ·
[Security testing](docs/guides/security-testing.md) ·
[Guardrails](docs/guides/guardrails.md) ·
[Business approvals](docs/guides/approvals.md) ·
[Architecture](docs/architecture/overview.md) ·
[Threat model](docs/security/threat-model.md)
