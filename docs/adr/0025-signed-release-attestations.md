# ADR-0025: A release decision is signed, so it can be checked where the platform cannot be asked

**Status:** accepted · **Date:** 2026-12-14

## Context

A release decision is bound to an artifact digest (ADR-0016), to the behavioral settings its
evidence ran with (ADR-0024), and to an evidence document with a digest (ADR-0005). All of that
lives in the platform's database. A gated deployment through the platform reads it there, but a
deployment the platform does not perform cannot: an on-premise operator applying a manifest
(`manifest` adapter), a CI job in another system, an admission check in front of a cluster.
They get a JSON file they have to take on trust, or they need an API key to the platform.

Eval and observability products gate on thresholds and promote labels; none we found hands out
the decision as signed evidence bound to what was evaluated. The tool gateway already signs
receipts with Ed25519 in DSSE envelopes (ADR-0021), so the machinery exists.

## Decision

**Every release decision is signed when it is recorded**, PASS or not, if the platform has a
signing key. The envelope is stored on the decision row (`release_decisions.attestation`,
migration 0033) and never changes, like the decision. Without a key nothing is signed and
nothing else changes: the platform's own gate keeps reading the database.

**The format is an in-toto Statement v1 in a DSSE envelope** (`payloadType`
`application/vnd.in-toto+json`), signed with Ed25519 over the DSSE pre-authentication encoding,
by the same code that signs receipts. Tools that read in-toto statements can parse it; the
predicate is ours.

- `subject`: the release's artifact, `{name: <image reference or agent@version>, digest:
  {sha256: …}}`. For an OCI image this is the image id the platform deploys by (ADR-0016), not a
  registry manifest digest.
- `predicateType`: `https://github.com/negativexq/agent-reliability-platform/blob/main/docs/attestations/release-decision-v1.md`,
  which documents the predicate.
- `predicate`: the decision and its reason, when and by which platform it was made, the
  workspace, release, agent and version, the policy with its digest, the evidence digest and
  the gate's fingerprint, the status of each rule, how many reviews approved or rejected it
  (no reviewer names: an attestation leaves the organization), and the behavior the evidence ran
  with: the fingerprints with their settings, and how many runs show none.

**Verification is offline and strict** (`agentrel attestation verify`). It needs the public key,
given by the operator (`agentrel attestation key` prints it); it does not ask the platform,
which is the party being checked. It passes only when:

1. the envelope verifies with a key the operator trusts, and the statement is the type above;
2. the decision is `PASS`;
3. the subject digest is the artifact about to run (`--artifact`, or the manifest's image);
4. when the artifact runs with declared behavior (`--behavior`, or the manifest's), the evidence
   ran with exactly that fingerprint and every run shows one: the rule `behavior_tested`
   applies (ADR-0024), not a weaker one. Given a manifest, the fingerprint is recomputed from
   its settings rather than taken from it.

Leaving out what to compare is a failure, not a lighter check (2026-12-15): without an artifact
(`--artifact` or a manifest) verification is refused, and so it is without `--behavior` when the
evidence ran with declared behavior. A signature alone says the platform made this decision about
some artifact, not that the one about to run is it. `--signature-only` checks just the signature
and the decision, for auditing a file; its output and its JSON (`"scope": "signature"`) say that
it clears no deployment.

**A manifest carries its attestation.** A deployment to a `manifest` target writes the release
decision's envelope and the target's declared behavior (keys and fingerprint) into the
manifest, so the operator can check it with nothing but the file and the public key.

**Keys come from the environment.** `AGENTREL_ATTESTATION_KEY` is the base64 Ed25519 seed,
`AGENTREL_ATTESTATION_KEY_ID` its id. Keys that signed earlier decisions stay listed as retired
(`AGENTREL_ATTESTATION_RETIRED_KEYS`, `id=public key` pairs), so attestations made before a
rotation still verify. `GET /attestation-keys` lists them.

## Consequences

- A decision can be checked by someone who has no account: the file, the public key and the
  artifact digest are enough. A forged or edited decision does not verify.
- A signature says the platform decided this; it does not make the decision better than its
  evidence. A BLOCK is signed too, so a verifier must check the decision, which the CLI does.
- There was no revocation at first: a later decision did not withdraw an earlier attestation. Since
  2026-12-23 there is a signed list of withdrawn artifacts, and `verify` asks for it
  ([ADR-0037](0037-a-signed-decision-can-be-taken-back.md)).
- The key is a secret in the platform's environment: anyone who can read it can sign. No KMS or
  HSM, as for the gateway's key.
- The subject is the image id, which a registry does not know. Registry digests, cosign and
  admission controllers need the registry support the backlog lists; compatibility with cosign's
  verification commands is not claimed.
- Decisions recorded before this, or while no key was set, have no attestation and cannot get
  one: signing later would date evidence after the fact.
