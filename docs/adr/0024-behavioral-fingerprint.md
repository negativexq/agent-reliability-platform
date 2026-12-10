# ADR-0024: A behavioral fingerprint binds a release to the settings it was evaluated with

**Status:** accepted · **Date:** 2026-12-10

## Context

A release decision is bound to an artifact: the agent version's image digest (ADR-0016), and
with `require_artifact_provenance` to runs that executed against a deployment of that image.
The image is not the whole agent. A deployment target injects environment variables, and some
of them change what the agent does: ACSP reads its model, API style, temperature and
structured-output mode from `LLM_*`. The same image at temperature 0.2 is not the agent a
release evaluated at temperature 1, and nothing compared them: a gated deployment checked the
digest, and promotion asked only that the digest had run healthy upstream. Rollback already
records the target configuration (migration 0031), but the whole configuration cannot be the
comparison: ports, database URLs, telemetry endpoints and resource limits differ between test
and production by design.

## Decision

**The target declares which settings are behavior.** A target lists env keys under
`behavior:` (`[LLM_MODEL, LLM_TEMPERATURE]`). Each must be set in the target's env and be a
literal: a secret reference is refused, since a credential is not behavior and its value is
never stored. Prompt, tool schemas and policies that live in the image are already covered by
its digest; settings a deployment injects are what the digest misses.

**A deployment records a behavioral fingerprint:** `sha256(canonical{artifact digest, declared
settings with their values})`, in `deployments.behavior_digest` (migration 0032), with the
values shown beside it. A target that declares nothing has none.

**Evidence names the agent it evaluated.** A run's provenance (the deployment it executed
against) carries the fingerprint and settings, and so does the release decision's evidence,
which already lists run provenance. With `require_artifact_provenance`, the policy rule
`behavior_consistent` (critical) fails evidence whose runs executed with different
fingerprints, and reports runs without one as missing evidence; it is not applied when no run
had a fingerprint.

**A gated deployment is held to it.** When the target declares behavior, `behavior_tested`
compares the fingerprint about to deploy with the one in the decision's evidence:

- equal: PASS;
- different: FAIL, naming the keys that differ (`LLM_TEMPERATURE: evaluated 1, deploying 0.2`);
- the evidence shows none (its runs did not execute on a deployment that declares behavior):
  FAIL, telling the operator to evaluate on one. A REVIEW would be a dead end: approving the
  release does not change what its evidence shows.
- some runs show it and the rest show none: FAIL, whatever the release policy asks of provenance.
  A run that cannot show its settings may have used any; the runs that show the deployed ones do
  not vouch for it.
- for a rollback, a mismatch is a WARN: a rollback restores what served before (with its
  recorded configuration) and must not be held in an emergency.

**Promotion means the same agent ran upstream:** with a fingerprint, the source deployment in
`promote_from` must have the same one, and the refusal says when only other settings did.

**Compatibility.** A target without `behavior` behaves as before, and an empty `behavior` is
left out of the recorded configuration, so its config reference does not change.

## Consequences

- An operator decides what counts as behavior. Leaving out a setting that matters is possible;
  the fingerprint is as good as the declaration. The ACSP example declares the four `LLM_*`
  settings it reads.
- A release evaluated on a deployment of another target (test) can ship to a target
  (production) with different ports and URLs, as long as the declared settings are equal: the
  comparison is by value, not by target.
- Declaring behavior on a target is a commitment: releases evaluated elsewhere no longer ship
  there until evaluated on a deployment that declares it.
- Found while testing this on ACSP: an evaluation keeps only spans that name its version, and
  one collector labelled every span with one version, so a run against a deployed version saw
  no tool path. The `docker_local` adapter now sets `OTEL_RESOURCE_ATTRIBUTES=service.version`
  (unless the target sets it), and the example collector inserts its version only where a span
  names none.
