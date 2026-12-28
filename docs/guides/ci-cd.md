# CI/CD integration

The `agentrel` CLI (`packages/cli`) talks only to the public API.
Configure `AGENTREL_API_URL` and `AGENTREL_API_KEY`. Create the key in **Settings → API
keys** with the access **CI**, or with
`uv run python -m agentrel_api.seed create-key ci@example.com engineer --use ci --days 90`. It runs
evaluations and asks the gate, and it can never approve a release
([ADR-0032](../adr/0032-keys-that-hold-less-than-their-member.md)). From two weeks before the key ends, every
`agentrel` command says so on stderr. To hear it elsewhere, add an
[alert rule](production-monitoring.md#5-alerts) for `key.ending`. The key can apply a policy and scenarios
from git but not approve them: after a change of either, the first deployment to production waits until a
reviewer has read it ([why](deployments.md#a-policy-and-tests-a-second-person-has-read)).

**For one agent's pipeline, choose the agent as well** (`--agent <slug>`). The key then finds nothing of another agent, and it cannot write
policies, scenarios or test suites, or deploy ([ADR-0052](../adr/0052-a-key-for-one-agent.md)). It is enough for the two commands below
with a policy's slug. A pipeline that applies policies or tests from git, or deploys, needs a CI key without an agent.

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
| 3 | REVIEW — the automated rules passed; a human must approve |
| 4 | INCONCLUSIVE — not enough trustworthy evidence to decide; fix the evidence first |

`test run` exits 0 when every execution passed, 1 when some failed, 4 when none failed but some
were inconclusive, and 2 when the run did not complete. The run is named after its suite (or
dataset) and version, e.g. `cs-regression · customer-service@2.0.1`, with ` on <env>` when it
targets an environment; pass `--name` to choose another.

When a suite plants [canaries](scenario-yaml.md#canaries), check the agent's log in the same job:
`docker logs my-agent 2>&1 | agentrel canary scan --run <run-id> --record` exits 1 when a planted
secret is in it and 4 when there was nothing to look at. `--record` stores the result with the run, so a
policy with `security.require_canary_log_scan` can decide on it: scan after `test run` and before
`gate` ([details](security-testing.md#planted-secrets-in-logs)).

When the platform signs decisions, a later job (or another organization's pipeline) can check
the release without an API key: `agentrel release attestation --release <id> -o
decision.intoto.json` saves it, and `agentrel attestation verify decision.intoto.json --key
<id>=<public key> --artifact <digest> --withdrawals withdrawals.json` exits 0 only for a PASS about that
artifact that nobody took back, 1 otherwise. `agentrel attestation withdrawals -o withdrawals.json` makes the
list; it counts for seven days
([signed release decisions](deployments.md#signed-release-decisions)).

A nightly job can also keep a signed checkpoint of the audit log, so that a rewritten log is noticed:
`agentrel audit checkpoint -o audit-checkpoint.json` ([why](audit-log.md#keep-a-checkpoint-somewhere-else)).

`.github/workflows/ci.yml` has three jobs:

1. **test** — ruff, the full pytest suite against a PostgreSQL service container, and the
   strict TypeScript build of the web UI.
2. **security-scan** — Trivy, run in parallel with the others:
   - `trivy fs` over the repository: the locked Python and npm dependencies (`uv.lock`,
     `package-lock.json`), the Dockerfiles and committed secrets.
   - `trivy image` over `agentrel-py:dev`, the platform image every demo agent image is built
     on: Debian packages, the Python environment and secrets in the layers.
   - The job fails on any HIGH or CRITICAL finding that has a fix available
     (`--ignore-unfixed`). Every finding at those severities is uploaded as SARIF to the
     repository's Security tab (categories `trivy-repository` and `trivy-image`).
   - The actions are pinned to commit SHAs, not tags, and Trivy itself to a release
     (`v0.77.0`): trivy-action and setup-trivy tags were rewritten with malicious code in
     March 2026 (CVE-2026-33634).
   - To run the same scan locally: `trivy fs --scanners vuln,secret,misconfig --severity
     HIGH,CRITICAL --ignore-unfixed .` and `trivy image --scanners vuln,secret --severity
     HIGH,CRITICAL --ignore-unfixed agentrel-py:dev`.
3. **reliability-gate** — the Phase 5 release pipeline
   ([deployments guide](deployments.md), ADR-0016). It works like this:
   - It migrates a fresh database and builds `agentrel-py:dev` plus the demo agent images on
     the runner's Docker engine. Each version's artifact digest is its image id.
   - It starts the API, worker and demo backend, then registers the image-bound versions and
     the environments (`demo-release-setup`).
   - **Negative control:** `scripts/release_pipeline.sh candidate 5.1.0` must end in BLOCK
     (exit 1), and promoting that release to `staging` must be refused (exit 1). If either
     succeeds, the job fails. This shows that a failing candidate cannot be promoted through
     the pipeline.
   - **Candidate:** `release_pipeline.sh candidate $CANDIDATE` deploys the image to `test`,
     runs `cs-regression` against that deployment and gates it with
     `high-risk-financial-release`, which requires artifact provenance. BLOCK and errors fail
     the job, and so does INCONCLUSIVE (not enough evidence). REVIEW only warns: a reviewer must approve in the UI before
     `release_pipeline.sh promote <release> staging` can succeed, and CI cannot approve on a
     reviewer's behalf.
   - JUnit, run JSON, evidence, deploy JSON and service logs are uploaded as the
     `reliability-evidence` artifact.

Deploy and rollback exit codes are 0 for HEALTHY/DEPLOYED, 1 for BLOCKED, 2 for failure and
3 for REVIEW_REQUIRED.

The admin key used in CI is generated per run for a throw-away database; never commit keys.
