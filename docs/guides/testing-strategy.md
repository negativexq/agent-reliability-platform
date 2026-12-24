# Testing strategy

| Layer | Location | Needs | What it proves |
|---|---|---|---|
| Unit | `tests/unit` | nothing | evaluators, policy engine and gate precedence, canonical digests, templating, SSRF guard, the guardrail policy against the real Cedar engine, Wilson intervals, pass^k and the scenario bootstrap, the demo agent's behavior (v1 passes all 15 scenarios; v2 fails exactly the approval scenarios) |
| Integration | `tests/integration` | PostgreSQL | job queue (claim/lease/heartbeat/retry/fencing/cancel), auth and roles, workspace isolation, immutability triggers, request limits, structured errors |
| End-to-end | `tests/e2e` | PostgreSQL | the full release story through the real API + worker + demo agent via ASGI transport: register → run → BLOCK → fix → REVIEW → approve → PASS; cancellation; crash recovery; real containers (needs Docker): deploy, roll back, and an isolated agent that reaches only its gateway; unreachable agent → INCONCLUSIVE; dataset runs; CLI exit codes |
| Browser | `tests/browser` | PostgreSQL, Node, the `browser` group and Chromium | the console in Chromium against the real API: sign-in and sign-out (the key is revoked), the release creator cannot approve, a reviewer approves and promotes to staging, a production failure becomes a regression test in a suite, another workspace sees nothing even with a direct link |

Integration tests use the `agentrel_test` database on the compose Postgres (port 5433),
rebuilt by Alembic at session start and emptied + re-seeded per test. They are skipped
when Postgres is unreachable — CI always provides it, so they always run there.

`make test` (`scripts/test.sh`, also what CI runs) splits all of these tests in four parts that run at the
same time, each with a database of its own; `PARTS=6 make test` makes six. Every test is in exactly one
part. One file or one test is still `uv run pytest <path>`.

What keeps a run short, and what to keep to in a new test:

- **Emptying the database deletes from the tables a test filled.** `TRUNCATE` makes new files for all 70
  tables: 1.2 s against 0.03 s, before every test.
- **A timeout fault is waited for in real time.** Lower the demo agent's 10 s in the test
  (`BACKEND_TIMEOUT_S`, `FAULT_TIMEOUT_DELAY_S`).
- **The demo agent answers a case the same way every time.** Repeats of one case ended alike in all of about
  1,750 executions, so a test that is not about repeats asks for `"repeat": 1`. Production refuses a run
  with fewer repeats than its scenarios say, so tests that deploy there set the demo up with `Once` (`tests/support/demo.py`).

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
