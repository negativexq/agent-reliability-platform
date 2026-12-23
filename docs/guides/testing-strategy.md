# Testing strategy

| Layer | Location | Needs | What it proves |
|---|---|---|---|
| Unit | `tests/unit` | nothing | evaluators, policy engine and gate precedence, canonical digests, templating, SSRF guard, the guardrail policy against the real Cedar engine, Wilson intervals, pass^k and the scenario bootstrap, the demo agent's behavior (v1 passes all 15 scenarios; v2 fails exactly the approval scenarios) |
| Integration | `tests/integration` | PostgreSQL | job queue (claim/lease/heartbeat/retry/fencing/cancel), auth and roles, workspace isolation, immutability triggers, request limits, structured errors |
| End-to-end | `tests/e2e` | PostgreSQL | the full release story through the real API + worker + demo agent via ASGI transport: register → run → BLOCK → fix → REVIEW → approve → PASS; cancellation; crash recovery; unreachable agent → INCONCLUSIVE; dataset runs; CLI exit codes |
| Browser | `tests/browser` | PostgreSQL, Node, the `browser` group and Chromium | the console in Chromium against the real API: sign-in and sign-out (the key is revoked), the release creator cannot approve, a reviewer approves and promotes to staging, a production failure becomes a regression test in a suite, another workspace sees nothing even with a direct link |

Integration tests use the `agentrel_test` database on the compose Postgres (port 5433),
rebuilt by Alembic at session start and truncated + re-seeded per test. They are skipped
when Postgres is unreachable — CI always provides it, so they always run there.

Browser tests build the console once per session (or use `E2E_WEB_DIST`) and serve it from
the same origin as an in-process API server on a free port. Data is arranged through the API
and the in-process worker, as in the integration tests; the assertions are what a person sees
and does. An uncaught error in the page fails the test. Run them with `make test-browser`
after `uv sync --group browser` and `uv run playwright install chromium`; without the group
they are skipped. CI runs them after the web build.

Principles: no mocks of the platform's own components in e2e tests (only the network hop
to the demo agent is an in-process ASGI transport); no paid LLM calls; no snapshot tests of
non-deterministic data. `make demo` against running services is the manual counterpart of
the e2e story.
