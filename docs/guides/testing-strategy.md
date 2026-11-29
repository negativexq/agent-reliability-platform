# Testing strategy

| Layer | Location | Needs | What it proves |
|---|---|---|---|
| Unit | `tests/unit` | nothing | evaluators, policy engine and gate precedence, canonical digests, templating, SSRF guard, Wilson intervals, the demo agent's behavior (v1 passes all 15 scenarios; v2 fails exactly the approval scenarios) |
| Integration | `tests/integration` | PostgreSQL | job queue (claim/lease/heartbeat/retry/fencing/cancel), auth and roles, workspace isolation, immutability triggers, request limits, structured errors |
| End-to-end | `tests/e2e` | PostgreSQL | the full release story through the real API + worker + demo agent via ASGI transport: register → run → BLOCK → fix → REVIEW → approve → PASS; cancellation; crash recovery; unreachable agent → INCONCLUSIVE; dataset runs; CLI exit codes |

Integration tests use the `agentrel_test` database on the compose Postgres (port 5433),
rebuilt by Alembic at session start and truncated + re-seeded per test. They are skipped
when Postgres is unreachable — CI always provides it, so they always run there.

Principles: no mocks of the platform's own components in e2e tests (only the network hop
to the demo agent is an in-process ASGI transport); no paid LLM calls; no snapshot tests of
non-deterministic data. `make demo` against running services is the manual counterpart of
the e2e story.
