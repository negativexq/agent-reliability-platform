# Deployments, promotion and rollback

Phase 5 connects release decisions to what actually runs. Design: [ADR-0016](../adr/0016-release-engineering-deployments.md).

## Concepts

| Term | Meaning |
|---|---|
| Artifact | An OCI image bound to an agent version when the version is created (`artifact: {type: oci_image, image_id, reference, labels}`). The image id becomes the version's `artifact_digest`; it cannot change. |
| Target | Operator configuration in `infra/deploy-targets.yaml` (or `AGENTREL_DEPLOY_TARGETS_FILE`): adapter, container name, port, env, labels the image must carry. Users never edit it through the API. |
| Environment | Workspace object pointing at a target: kind, gate (`none` / `release`), `promote_from`, required role, auto-rollback, and whether it takes only an approved policy and [approved tests](#a-policy-and-tests-a-second-person-has-read). |
| Deployment | One attempt to make an artifact serve an environment, with its checks, lifecycle events, adapter details and health. |

## Run the local demo

```bash
make dev                       # API, worker (with .env), demo agent/backend, web UI
make demo-images               # builds agentrel-py:dev and agentrel/cs-demo-agent:{5.0.0,5.1.0,5.1.1}
uv run agentrel demo-setup     # if not done yet
uv run agentrel demo-release-setup
```

`demo-release-setup` inspects the local images and registers 5.0.0 (v1), 5.1.0 (approval
bypass defect) and 5.1.1 (fixed), each bound to its image id. It also creates these
environments:

| Environment | Target | Gate | Promote from | Role |
|---|---|---|---|---|
| development | local-dev :18110 | none | — | engineer |
| test | local-test :18120 | none | — | engineer |
| staging | local-staging :18130 | release | test | reviewer |
| production | local-production :18140 | release | staging | admin |
| acme-onprem | acme-onprem (manifest) | release | staging | admin |

### When the images were built again

A version is bound to the id of one image, so that nobody can put another one behind an approved version. `make demo-images` after a change in the code makes new
images with new ids, and Docker may drop the old ones. The versions in the database still name those and cannot be deployed. `demo-release-setup` then stops and names them; it changes nothing.

For your own agent, register a new version with the new image. The demo's version numbers are fixed, so give it a new, empty database. Your data stays where it is:

```bash
docker compose exec postgres createdb -U agentrel agentrel_release_try
export AGENTREL_DATABASE_URL=postgresql+psycopg://agentrel:agentrel@localhost:5433/agentrel_release_try
make dev
```

`make dev` fills the new database. Then run the two setup commands, as above. To go back, start the platform from a shell without the variable.

### Settings

The worker resolves `secret:CS_GATEWAY_TOKEN_KEY` from `AGENTREL_SECRET_CS_GATEWAY_TOKEN_KEY`
in `.env`. `make setup` (`scripts/ensure_gateway_key.py`) writes both values.

## The pipeline

```bash
make release-candidate VERSION=5.1.0   # = scripts/release_pipeline.sh candidate 5.1.0
```

1. Deploy the version's image to `test` and wait until it is healthy.
2. Run `cs-regression` against that deployment (`agentrel test run --env test`). The run pins
   the deployment id, endpoint and digest.
3. Gate the release with `policies/high-risk-financial-release.yaml`. That policy requires
   artifact provenance, so evidence from anything other than this exact image fails or is
   missing.

Results with the demo data:

| Version | Gate |
|---|---|
| 5.1.0 | **BLOCK**, exit 1 (`approval_bypasses`, `critical_failures`) |
| 5.0.0, 5.1.1 | **REVIEW**, exit 3 |

A reviewer approves a release in the UI (Releases) or with
`agentrel release review --release <id> --verdict approve`. The reviewer must be a different
principal than the release creator.

`production` and `acme-onprem` also ask that a second person has read the policy and the tests. The reviewer
approves each once, on its page or with their own key:

```bash
AGENTREL_API_KEY=<reviewer key> uv run agentrel policy approve high-risk-financial-release
AGENTREL_API_KEY=<reviewer key> uv run agentrel test approve cs-regression
```

Promotion:

```bash
uv run agentrel deploy --env staging --release <release-id> --reason "promote 5.1.1"
uv run agentrel deploy --env production --release <release-id> --reason "go live"
```

| Exit code | Result |
|---|---|
| 0 | HEALTHY, or DEPLOYED for a `not_observable` target |
| 1 | BLOCKED |
| 2 | failed |
| 3 | REVIEW_REQUIRED |

The UI shows the same information under **Operations → Environments**. A deployment page
lists every check with its reason, the lifecycle events, the adapter details, the artifact,
the config ref and the authorizing decision.

## Why a deployment is refused

| Check | Fails when |
|---|---|
| `target_configured` | the environment's target is missing from operator config |
| `artifact_bound` | the version has no image |
| `target_accepts_agent` | the target's `org.agentrel.agent` label is for another agent |
| `release_decision` | gated environment and no release, no decision, or a decision other than PASS (REVIEW → REVIEW_REQUIRED) |
| `release_matches_version` | the release is for another version or digest |
| `decision_artifact` | the decision's evidence names another digest |
| `policy_approved` | the environment takes only an approved policy, and nobody has approved the version this release was decided under (WARN for a rollback) |
| `tests_approved` | the environment takes only approved tests, and nobody has approved the scenarios or the dataset version exactly as the release's runs ran them, or a run added faults of its own or repeated a scenario less often than it says, or an LLM judge graded with a version nobody has approved (WARN for a rollback) |
| `baseline_served` | the environment takes only approved tests, the policy limits the drop in task success, and the release was compared with a version that did not serve in a gated environment when it was decided (WARN for a rollback; passes before the first version has served) |
| `promotion` | the digest has not been healthy in `promote_from` (with the same behavioral settings, when the target declares them) |
| `behavior_tested` | the target declares behavior and the release was evaluated with other settings, or its evidence cannot show which for every run (WARN for a rollback) |

The role check (403) and the "one deployment in progress per environment" rule (409) apply
before any checks run.

At deploy time the adapter verifies again that the image exists, that its id equals the
digest, and that its labels match agent and version. It runs the image by id.

## A policy and tests a second person has read

A release is decided by a policy, so whoever writes the policy decides what ships. A pipeline that keeps
policies in git writes them with a `ci` key, and could loosen one and pass its own release. An environment
can therefore take only a policy version that a reviewer approved
([ADR-0035](../adr/0035-a-policy-a-reviewer-has-read.md)).

- It is on for new production and on-premise environments. Others accept any policy, and their page says so.
  An admin changes it on the environment's page, or with `PATCH /api/v1/environments/<slug>` and
  `{"require_approved_policy": true}`.
- A reviewer approves a version on the policy's page, which lists what changed since the last approved one.
  Its author cannot, and no CI or MCP key can. Each new version needs its own approval.
- The check runs when somebody deploys. Withdrawing an approval blocks the next deployment and leaves what
  runs alone.
- Working alone? You cannot approve your own policy: turn the setting off.

The tests are the other half: a check taken out of a scenario lets the same release pass
([ADR-0036](../adr/0036-tests-a-reviewer-has-read.md)). The setting is `require_approved_tests`.

- A reviewer opens **Approval** on a suite (Test suites), or a dataset's page. It lists what was added, taken
  out and changed since somebody last read it. `agentrel test approve <suite> --show` prints the same,
  `--dataset` is for datasets, and `--withdraw` takes an approval back.
- Editing, adding or removing a scenario asks again. Nobody who wrote or chose something new can approve it.
- **LLM judges** that graded the release need it too, each version on its own: the judge's page, or
  `agentrel test approve <judge> --judge`. Nobody who wrote what is new in it can approve it.
- A run started with `--repeat 1` for a scenario that says 3 does not count as approved.
- The approval is for a content, so it also counts for runs made before it. If the suite changed after the
  run, run it again.
- Many small edits a day? Keep the suite that decides a release apart from the one you work with.

## Rollback

```bash
uv run agentrel rollback --env production --reason "error rate regression"
uv run agentrel rollback --env production --to <deployment-id> --reason "..."
```

Rollback applies only to the serving deployment (DEPLOYED, HEALTHY or UNHEALTHY). It restores
an earlier deployment of the same agent that served this environment, was observed healthy,
was superseded normally, and differs from what serves now: another image, or the same image with
another recorded configuration (a model or prompt changed by redeploying the same image).

In gated environments, a rollback still requires the restored release's latest decision to be
PASS.

The rollback is a new deployment (`kind: rollback`) with its own checks and events. The
replaced deployment ends as `ROLLED_BACK`. If an environment has `auto_rollback: true`, an
`UNHEALTHY` result after deploying triggers the same rollback automatically, once. That also holds when
nobody could see whether the version works: the check failed, or the worker died before it.

## Health after the deploy

A container that ends is started again by the Docker engine, also after the machine restarted; one that somebody stopped stays
stopped. Each time is an event on the deployment, so a version that dies every hour does not look healthy.

Every five minutes the worker looks at each serving deployment again (`AGENTREL_DEPLOYMENT_HEALTH_MINUTES`,
0 turns it off). One that stops answering becomes `UNHEALTHY`, and the event `deployment.unhealthy` goes to
the channels whose [alert rules](production-monitoring.md) ask for it, once each time it happens.

A version that has worked is not rolled back by itself unless the environment says so. What broke is often something it
needs, a database or a model provider, and an older version would need it too. **Roll back** on the deployment's
page is one click. A version that was never healthy is rolled back as after the deploy.

If your versions rather break by their own fault, let the platform go back
([ADR-0047](../adr/0047-going-back-by-itself-later.md)): on the environment's page, *If it breaks later*, or

```http
PATCH /api/v1/environments/production   {"rollback_after_minutes": 30}    (0 to 1440; 0: never)
```

It needs three failed looks in a row and that much time, tries once, and does not go back a second time from there. The event
`deployment.rolled_back` tells the channels that ask for it.

These checks leave out the smoke request (below) while the deployment is healthy, since it can cost a
model call. An unhealthy one has to pass it to be healthy again.

A rollback restores the configuration with the image. Every deployment records the target
configuration it ran with (`target_config`: env, ports, resources, smoke check; secret *names*,
never their values), and a rollback runs the restored deployment's, shown as the
`config_restored` check and an equal `config`. A model, prompt or setting that changed in the
targets file after that deployment does not carry into the rollback. Secret values are resolved
again at deploy time, so a rotated secret stays rotated. The target must still be configured;
deployments made before configurations were recorded roll back with the current one, and the
check says so (`WARN`).

**What rollback does not undo:**

- business operations the replaced version performed (refunds, messages, tickets);
- database migrations;
- any other external side effect.

Treat these as irreversible. Write compensating procedures for them, and keep artifacts
backward compatible with the data they share.

## On-premise (manifest adapter)

For `acme-onprem`, the platform writes a manifest pinned to the digest
(`AGENTREL_DEPLOY_MANIFEST_DIR`). The customer applies it. Health is `not_observable`, so the
deployment stays `DEPLOYED` and is never shown as healthy. Promotion from such an environment
counts delivery, not health. When the release decision was signed, the manifest carries it
(`attestation`), with the behavior the target declares (`behavior`): the customer can check it
before applying, as below.

## Signed release decisions

With a signing key, every release decision is signed when it is recorded, PASS or not, as an
in-toto statement in a DSSE envelope ([ADR-0025](../adr/0025-signed-release-attestations.md),
[predicate](../attestations/release-decision-v1.md)). Anyone with the public key can check it
without an account on the platform.

```bash
# the platform: a 32-byte Ed25519 seed, base64, kept as a secret
export AGENTREL_ATTESTATION_KEY="$(openssl rand -base64 32)"
export AGENTREL_ATTESTATION_KEY_ID=acme-release-2026

# or a key that stays in Vault or OpenBao, and no AGENTREL_ATTESTATION_KEY (ADR-0042)
export AGENTREL_ATTESTATION_VAULT_URL=https://vault.example.com:8200
export AGENTREL_ATTESTATION_VAULT_KEY=agentrel-release     # an ed25519 key of the transit engine
export AGENTREL_ATTESTATION_VAULT_TOKEN_FILE=/run/vault/token   # or _TOKEN
export AGENTREL_ATTESTATION_VAULT_CA_FILE=/run/vault/ca.pem     # only for a certificate of a CA of your own

agentrel attestation key                       # acme-release-2026=<public key>: hand it over
agentrel release attestation --release <id> -o decision.intoto.json
agentrel attestation withdrawals -o withdrawals.json   # what was taken back since; a new one every week

# the operator, offline: exit 0 only for a PASS about this image and this behavior
agentrel attestation verify decision.intoto.json --key acme-release-2026=<public key> \
  --artifact sha256:<image id> --behavior sha256:<fingerprint> --withdrawals withdrawals.json
agentrel attestation verify --manifest acme-onprem-….json --key acme-release-2026=<public key> \
  --withdrawals withdrawals.json
```

`verify` refuses an envelope whose signature does not verify with a key given to it, a decision
other than PASS (`--any-decision` reads one anyway), another artifact, and evidence that did not
run with exactly the given behavior or has runs that show none. It also refuses a check that
leaves out the artifact, the behavior when the evidence ran with one, or the list of withdrawals
(`--no-withdrawals` goes on without it, and says so): a valid signature does
not make the artifact about to run the one decided on. To audit only who signed a file, pass
`--signature-only`; it says it cleared no deployment. Given a manifest, it takes the
image from it and recomputes the fingerprint from the manifest's settings, so a setting changed
after the decision is caught. The console shows whether a decision is signed and downloads it
(*Attestation* on the release page).

Rotate by setting a new key and id, and list the old public key in
`AGENTREL_ATTESTATION_RETIRED_KEYS` (`old-id=<public key>`) so earlier attestations still verify.
Decisions made without a key are never signed later.

### Taking a decision back

Something turned out to be wrong with a version that passed. A reviewer opens its release and clicks
**Withdraw…**, or:

```bash
agentrel release withdraw --release <id> --reason "logs card numbers"
```

This is about the image, so every release of it is BLOCK from then on. A new evaluation needs a reviewer,
whatever the policy says. Signed decisions already handed out stop counting for whoever checks them with a list
made after that ([ADR-0037](../adr/0037-a-signed-decision-can-be-taken-back.md)). What runs keeps running: the
page says where, and you roll it back there. A rollback never brings a withdrawn image back.

## Adding a target

Edit the targets file (operator access only) and restart the worker. Valid adapters are
`docker_local` and `manifest`. Fields are validated strictly:

- container names and labels must match safe patterns;
- the port must be in a valid range;
- env values are literals or `secret:NAME`.

An agent can answer its health endpoint and still be unable to work: ACSP deployed without its
model key answered `/ready` and replied from fallbacks. A `docker_local` target may name one real
request that decides health after the health endpoint answers:

```yaml
    smoke:
      path: /agent/chat
      headers: {Authorization: "secret:ACSP_TOKEN"}
      body: {conversation_id: "smoke-{deployment_id}", customer_id: 3,
             message: "What is the status of order 5?", execution_mode: live_proposal}
      expect: {model__isnull: false, fallback_message__isnull: true}
      timeout_seconds: 60
```

The deployment is `HEALTHY` only if the reply has `expect_status` (200) and matches `expect`, in
the filter language of the state checks. A failed request is sent again (`attempts`, default 2,
`retry_delay_seconds` apart): a provider hiccup can look like a missing provider, as ACSP replies
from fallbacks either way. A missing secret is not retried. Otherwise it is `UNHEALTHY`, with the request, its status
and the terms that failed in its health details (never the headers or the whole reply), and an
environment with `auto_rollback` rolls back. Pick a request without side effects: it runs on
every deployment and every health check someone asks for.

### Behavior: the settings a release is held to

The image is not the whole agent: the same image with another model or temperature behaves
differently, and a release evaluated with one should not ship with the other. A target lists the
env keys that shape behavior ([ADR-0024](../adr/0024-behavioral-fingerprint.md)):

```yaml
    env: {LLM_MODEL: gpt-6-luna, LLM_TEMPERATURE: "1", DATABASE_URL: ..., LLM_API_KEY: "secret:OPENAI"}
    behavior: [LLM_MODEL, LLM_TEMPERATURE]
```

Each deployment records a behavioral fingerprint, the hash of its image and these values. A run
against a deployment carries it in its provenance, so the release decision's evidence names the
agent it evaluated; a policy with `require_artifact_provenance` also fails evidence that mixes
fingerprints (`behavior_consistent`). A gated deployment whose target declares behavior must
match the evaluated fingerprint (`behavior_tested`), and a promotion needs the same fingerprint
healthy in `promote_from`. A mismatch is refused with the keys that differ
(`LLM_TEMPERATURE: evaluated 1, deploying 0.2`); evidence that cannot show its settings (its runs
did not execute on a deployment that declares behavior) is refused too, so evaluate there. So is
evidence where only some runs show theirs, even under a policy that does not ask for provenance.

List only literal settings: a secret is a credential, not behavior, and its value is never
stored. Ports, URLs, telemetry and resource limits differ between environments by design and
stay out. Prompt, tools and policies inside the image are covered by its digest. A target that
declares no behavior is checked by image only, as before, and keeps its config reference.

A `docker_local` deployment also sets `OTEL_RESOURCE_ATTRIBUTES=service.version=<version>`
unless the target sets it, so an agent whose SDK reads it names the version that runs: an
evaluation keeps only the spans of the version it tests.

### An agent that reaches only its gateway

A container with a published port can connect to everything the machine can. With `isolation` it reaches the
[tool gateway](tool-receipts.md#no-way-around-it) and nothing else ([ADR-0045](../adr/0045-no-way-around-the-gateway.md)):

```yaml
    isolation:
      network: agents-only             # an internal Docker network, made by you
      gateway: http://gateway:8300     # the gateway as the agent sees it
      probe_token: secret:PROBE_TOKEN  # the gateway's boundary.token
      # helper_image: agentrel-py:dev  # has agentrel-gateway; must be on the engine already
```

```bash
docker network create --internal agents-only
docker network connect --alias gateway agents-only my-gateway
```

On Linux add `-o com.docker.network.bridge.gateway_mode_ipv4=isolated` to the first command (Docker 28 or later). Without it the agent
can still reach the host itself.

Put the gateway on that network, the model proxy if the agent uses a model, and nothing else. A second container, `<name>-port`,
forwards the published port, because Docker publishes none from an internal network. With `gateway` and `probe_token` each deployment and each health check
also tries from the agent's place what can be reached. If there is a way around the gateway, the deployment is `UNHEALTHY`.

**On Kubernetes** the platform does not deploy. The same rule is a [NetworkPolicy](https://kubernetes.io/docs/concepts/services-networking/network-policies/).
This one was written from the documentation and **not tried on a cluster**:

```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata: {name: agent-only-to-gateway, namespace: agents}
spec:
  podSelector: {matchLabels: {app: my-agent}}
  policyTypes: [Egress]
  egress:
    - to: [{podSelector: {matchLabels: {app: agentrel-gateway}}}]
      ports: [{protocol: TCP, port: 8300}]
    - to: [{namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: kube-system}},
            podSelector: {matchLabels: {k8s-app: kube-dns}}}]
      ports: [{protocol: UDP, port: 53}, {protocol: TCP, port: 53}]
```

Some network plugins accept a policy and do not apply it. So run `agentrel-gateway probe` as a job with the agent's labels.

The `docker_local` adapter needs the worker to have Docker access. Docker access is
root-equivalent on that host, so run such a worker only where that is acceptable.
