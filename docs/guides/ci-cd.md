# CI/CD integration

The `agentrel` CLI (`packages/cli`) talks only to the public API.
Configure `AGENTREL_API_URL` and `AGENTREL_API_KEY` (an engineer-role key; create one with
`uv run python -m agentrel_api.seed create-key ci@example.com engineer`).

```bash
agentrel --json test run --agent customer-service --version 2.0.1 --suite cs-regression \
  --junit artifacts/junit.xml > artifacts/run.json
agentrel gate --agent customer-service --release 2.0.1 --policy high-risk-financial-agent \
  --run <run-id> --baseline-run <baseline-run-id> --evidence artifacts/evidence.json
```

| Gate exit code | Meaning |
|---|---|
| 0 | PASS |
| 1 | BLOCK |
| 2 | usage / API / infrastructure error |
| 3 | REVIEW or INCONCLUSIVE — a human must act |

`test run` exits 0 when every execution passed and 1 otherwise.

`.github/workflows/ci.yml` has two jobs:

1. **test** — ruff, the full pytest suite against a PostgreSQL service container, and the
   strict TypeScript build of the web UI.
2. **reliability-gate** — migrates a fresh database, starts the API, worker, demo backend
   and demo agent, runs the baseline and candidate suites, and runs the gate. BLOCK and
   errors fail the job; REVIEW/INCONCLUSIVE emit a warning. JUnit, run JSON, evidence and
   service logs are uploaded as the `reliability-evidence` artifact.

The admin key used in CI is generated per run for a throw-away database; never commit keys.
