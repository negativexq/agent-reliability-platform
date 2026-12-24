# ADR-0016: Release engineering — artifact binding, environments, deployment adapters, rollback

**Status:** accepted · **Date:** 2026-11-29

## Context

§26–28 and §44 (Phase 5) ask for:

- a CLI and GitHub Actions integration;
- immutable release evidence bound to the artifact that will run;
- a local deployment adapter;
- environment promotion and rollback.

Acceptance: *a failing candidate cannot be promoted through the provided CI pipeline; a
successful candidate can be deployed to the controlled demo environment and rolled back.*

Until Phase 4, a release decision named an `artifact_digest`, but that digest was computed
from the agent version's configuration. Nothing tied it to the bytes that would run, so a
PASS could be obtained for one thing and something else could be deployed (test-to-deploy
TOCTOU, §26).

## Decision

### 1. An agent version may be bound to an OCI image; the image id is its artifact digest

`AgentVersion.artifact = {type: oci_image, image_id, reference, labels}`. When it is set,
`artifact_digest` is the image id (`sha256:…`, content-addressed by the engine). The
immutability trigger from Phase 0 already forbids changing either afterwards.

The demo builds one image per version (`infra/demo-agent.Dockerfile`). The behaviour variant
is baked in through `CS_AGENT_VARIANT` and labels `org.agentrel.{agent,version,variant}`. The
pinned agent refuses requests for another variant (409) and reports variant and version on
`/health`. Choosing a version therefore means choosing an image, and the image cannot be
told at run time to behave like another version.

### 2. Evidence is produced against the deployment, not against a look-alike

A run can name `deployment_id` or `environment`. The run pins `run.config.target` with:

- `deployment_id`, `environment`, `artifact_digest`, `endpoint`, `config_ref`.

The worker sends the agent calls to that deployment's endpoint. If the deployment stops
serving before an execution starts, the execution errors instead of silently hitting
whatever now listens there.

Policy option `release.require_artifact_provenance` adds the critical rule
`artifact_provenance`:

| Outcome | When |
|---|---|
| PASS | every gating run ran against a deployment of exactly the released digest that was still serving when the run finished |
| MISSING_EVIDENCE | a run was not made against a deployment |
| FAIL | a run used another digest, or its deployment was replaced while it ran |

The release evidence records the artifact and the per-run provenance.

### 3. Environments and an explicit deployment lifecycle

**Environments** are workspace rows:

- `kind`: development, test, staging, production or onprem;
- `target`: a name in operator configuration;
- `gate`: `none` or `release`;
- `promote_from`: the predecessor environment;
- `required_role` and `auto_rollback`.

Staging, production and on-prem must be gated.

**Lifecycle.** Transitions are checked by `lifecycle.check_transition`:

`CREATED → EVALUATING → BLOCKED | REVIEW_REQUIRED | APPROVED → DEPLOYING → DEPLOYED → HEALTHY | UNHEALTHY → ROLLING_BACK → ROLLED_BACK`

There are two extensions:

- `FAILED`: the adapter or the health check failed before the deployment served.
- `SUPERSEDED`: a newer deployment replaced this one normally.

Every transition is an append-only `deployment_events` row, and every decision is audited
(`deployment.*`).

**Deployment checks** are deterministic and recorded on the deployment:

- `target_configured`, `artifact_bound`, `target_accepts_agent`.
- For gated environments:
  - `release_matches_version` (same version and same digest);
  - `release_decision` (PASS → APPROVED, REVIEW → REVIEW_REQUIRED, anything else → BLOCKED);
  - `decision_artifact` (the decision's evidence names this digest).
- `promotion`: the same digest is currently healthy (or was healthy and then superseded) in
  `promote_from`. For a `not_observable` target, it was delivered there.
- `rollback_target` for rollbacks. In gated environments, a rollback still re-checks that the
  restored release's latest decision is PASS.

**Database guarantees:**

- Partial unique indexes allow one active deployment per environment and one in-progress
  deployment per environment.
- Requests take a row lock on the environment.
- A trigger forbids DELETE and any change to a deployment's identity columns (artifact,
  release, decision, target, config ref, kind, requester).

### 4. Deployment adapters behind a small interface

`DeploymentAdapter` has three operations: `verify_artifact`, `deploy` and `health`. Targets
live in operator YAML (`AGENTREL_DEPLOY_TARGETS_FILE`, default `infra/deploy-targets.yaml`)
and are validated with strict patterns. Users choose an environment, never a command, an
image reference, a port or a container name. `config_ref = name@sha256(target config)`
records which configuration was used.

- **`docker_local`** calls the docker CLI with a fixed argv and no shell:
  - It runs the image **by id** after checking that its labels match the agent and version.
  - Hardening: port published on 127.0.0.1 only, `--cap-drop ALL`, `no-new-privileges`,
    read-only root fs with tmpfs, and memory/CPU/pid limits.
  - Secrets (`secret:NAME` → `AGENTREL_SECRET_NAME`) are passed as `--env NAME`, with the
    value in the subprocess environment, never on the command line or in the database.
  - Swap: rename the serving container to `-prev`, start the new one, and restore the old one
    if the start fails. *Amended 2026-12-24:* a `docker run` without an answer in time says
    nothing about the container, so the engine is asked: the new one counts if it runs, else
    the old one is restored. `-prev` is removed only when another container runs in its place;
    before, a run that timed out left the old one stopped and the next deployment removed it.
  - Health is `healthy` only if the engine reports the expected image id and deployment label
    **and** `/health` returns 200.
- **`manifest`** (on-premise) writes a digest-pinned manifest for the customer to apply. The
  platform cannot observe health, so the deployment stays `DEPLOYED` with health
  `not_observable`. This is never reported as healthy.

### 5. Rollback restores a previously approved, different artifact

Manual rollback (`POST /deployments/{id}/rollback`, reason required) applies only to the
serving deployment. The candidate is an earlier `SUPERSEDED` deployment in the same
environment, for the same agent, with a **different** digest, that was observed healthy. The
rollback is a new deployment of kind `rollback` and goes through the same checks and
adapter. On success, the replaced deployment becomes `ROLLED_BACK`.

With `auto_rollback`, an `UNHEALTHY` result after deploy starts the same rollback as the
system actor. For a version that breaks later see [ADR-0047](0047-going-back-by-itself-later.md).

### 6. CLI and CI

New commands: `agentrel deploy`, `rollback`, `env list`, `release show`, `release review`,
`artifact inspect`, `demo-release-setup`, and `test run --env`.

Deploy exit codes:

| Exit code | Result |
|---|---|
| 0 | HEALTHY or DEPLOYED |
| 1 | BLOCKED |
| 2 | failure |
| 3 | REVIEW_REQUIRED |

`scripts/release_pipeline.sh` is the pipeline used by CI and the demo:

- **candidate:** deploy to test, run the suite against that deployment, gate;
- **promote:** deploy a release to an environment.

The `reliability-gate` job in `.github/workflows/ci.yml`:

1. builds the images;
2. runs a negative control: 5.1.0 must BLOCK and staging must refuse it;
3. gates the candidate: BLOCK and INCONCLUSIVE (exit 4) fail the job, REVIEW (exit 3) warns,
   because a human must approve in the UI and CI cannot.

## Consequences

- A release that BLOCKs, or that has not been reviewed, cannot reach a gated environment
  through any path: API, CLI, UI or rollback.
- The worker running `docker_local` needs access to the Docker engine. That access is
  root-equivalent on the host and is the reason targets are operator-only configuration. Web
  users never reach the Docker socket, a shell or privileged operations.
- **Not handled:**
  - rollback of database migrations or business side effects performed by the replaced
    version;
  - registry pulls and image signatures;
  - multi-replica or traffic-shifting deployments.

  See known limitations.
- Health checks are evaluated when deploying and on request. There is no periodic monitor
  yet (Phase 6).

## Alternatives considered

- **Kubernetes or Compose adapters first:** heavier, and no better for proving the
  invariants. The interface allows them later.
- **Hashing the version config as the artifact:** rejected because it does not identify what
  runs.
- **Letting CI approve REVIEW releases:** rejected because it would remove the human control
  that the high-risk policy requires.
