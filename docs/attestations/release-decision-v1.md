# Release decision predicate, v1

Predicate type:
`https://github.com/negativexq/agent-reliability-platform/blob/main/docs/attestations/release-decision-v1.md`

An [in-toto Statement v1](https://github.com/in-toto/attestation/blob/main/spec/v1/statement.md)
with this predicate says that an AgentReliability platform made a release decision about the
subject: a gate over evaluation evidence, by a deterministic policy (ADR-0006), possibly after
human review. It travels in a [DSSE](https://github.com/secure-systems-lab/dsse) envelope with
payload type `application/vnd.in-toto+json`, signed with Ed25519 over the DSSE
pre-authentication encoding ([ADR-0025](../adr/0025-signed-release-attestations.md)).

## Subject

One entry: the release's artifact. `name` is the image reference the version was registered
with, or `<agent>@<version>`; `digest` is the artifact digest, for an OCI image the image id the
platform deploys by (`{"sha256": "…"}`), not a registry manifest digest.

## Predicate

| Field | Meaning |
|---|---|
| `decision` | `PASS`, `BLOCK`, `REVIEW` or `INCONCLUSIVE`. Only `PASS` releases the artifact; every decision is signed. |
| `reason` | The decision's reason, as the policy engine gave it. |
| `decidedAt` | When the decision was recorded (RFC 3339). |
| `verifier` | `id` (the platform's configured name) and `version`. |
| `workspace` | The workspace's slug. |
| `release` | `id`, `name`, and `decisionId`: the decision this statement signs. |
| `agent` | `slug` and `version`. |
| `policy` | `slug`, `version` and `digest` of the policy version applied, and `approvedAt`: when a reviewer had approved that version, or null when nobody had at the time of the decision. Decisions from before 2026-12-23 do not have the field. |
| `tests` | `runs`: how many evaluation runs the decision rests on; `approved`: how many of them ran only tests that a reviewer had approved at the time of the decision, as often as the tests say. With LLM judges also `judges`, how many versions graded, and `judgesApproved`, how many of those a reviewer had approved. Decisions from before 2026-12-23 do not have the field. |
| `withdrawal` | `id` and `at` of the last withdrawal of the artifact when this was decided, or null. A withdrawal with another id takes this decision back (below). |
| `evidence` | `digest` of the evidence document (`GET /releases/{id}/evidence`) and the gate's `fingerprint`, which reviews are bound to. |
| `rules` | Every rule with its `status` (`PASS`, `FAIL`, `MISSING_EVIDENCE`, `INCONCLUSIVE`, `NOT_APPLICABLE`). |
| `reviews` | How many reviews `approved` and `rejected` it. Reviewers are not named. |
| `behavior` | `evaluated`: the behavioral fingerprints the evidence ran with (ADR-0024), each with its settings; `runsWithout`: how many evaluation runs show none. |

## Verifying

A verifier trusts a public key it got out of band and accepts a statement only when the
signature verifies with it, `decision` is `PASS`, a subject digest is the artifact about to run,
and, when that artifact runs with declared behavior, `behavior.evaluated` holds exactly its
fingerprint and `runsWithout` is 0. A verifier that has no artifact to compare has not verified
a deployment. `agentrel attestation verify` does all of this, and refuses to pass without the
artifact (and the behavior, when the evidence ran with one); see
[deployments](../guides/deployments.md#signed-release-decisions).

It also needs to know whether the decision was withdrawn since
([ADR-0037](../adr/0037-a-signed-decision-can-be-taken-back.md)). `GET /api/v1/attestation-withdrawals` gives
a DSSE envelope of type `application/vnd.agentrel.withdrawals+json`, signed with the same key:

```json
{"version": 1, "issuer": "<verifier.id>", "workspace": "<slug>", "issuedAt": "<RFC 3339>",
 "withdrawn": [{"artifact": "sha256:…", "id": "<withdrawal id>", "at": "<RFC 3339>"}]}
```

A decision is void when its subject is on the list with an `id` other than its own `withdrawal.id`. The list
counts only when `issuer` and `workspace` are the decision's, and `issuedAt` is after `decidedAt` and recent
enough for the verifier (`agentrel attestation verify`: seven days, unless told otherwise).

The fingerprint is `sha256` over the canonical JSON (sorted keys, no whitespace, UTF-8)
of `{"artifact": <artifact digest>, "behavior": {<key>: <value>, …}}`.
