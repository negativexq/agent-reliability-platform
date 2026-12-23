# ADR-0041: Several gateways, one session

**Status:** accepted, built 2026-12-23 · **Date:** 2026-12-23 · **Extends:** ADR-0021, ADR-0034

## Context

A gateway was one process per agent. Whoever ran two of them had limits that did not hold. What a session has done
was known to one process, and unknown there means "not yet": how often a tool was called, which idempotency keys and
token proofs were used, whether private data was read.

Tried with two real processes and a policy that allows one refund per conversation. Each got a refund for the same
session at the same moment, with the demo backend's own checks switched off:

| | sessions with two refunds | with one |
|---|---|---|
| two gateways, each for itself | 60 of 60 | 0 |
| two gateways, one shared folder | 0 of 60 | 60 |

## Decision

**What must not be forgotten is shared; everything else stays apart.**

- `shared_dir` names a folder that all gateways of the agent can write. It holds what `spool_dir` held for restarts: one
  small file per session, and the used proofs. Facts about the customer are not in it.
- A gateway reads the session, decides and writes it while it holds the session's lock (`lockf`). It holds it for
  under a millisecond or so and never while it waits for a tool. A gateway that dies lets go of it. One that hangs costs the
  others that session (`503 session_busy`), not their service.
- Each gateway keeps its own `gateway_id`, signing key, chain and `spool_dir`. Two processes on one spool would fork the
  chain, so the second one no longer starts.
- End users are hashed with `user_key`, the same for all. By default the hash comes from the signing key, and those differ.
- On the platform a gateway is registered as a **copy of** another. The agent version still declares one name. A trace is
  matched to the chain of the copy that signed it.

**Send a session to one copy.** Balance on `X-Session-Id`. The limits hold without that. But a customer who identified
at one gateway is unknown at the other, which refuses. And a trace whose calls are in two chains is
`INCONCLUSIVE`: each closing receipt counts its own calls, so a missing one could not be told. A call that contradicts the
trace still fails it.

**A copy that does not share is noticed.** The first gateway in the folder writes a random id there. Every gateway with
`shared_dir` names that id in its signed checkpoints. When two copies are running and do not name the same one, the platform
opens the finding `sessions_not_shared` (high). It compares ids and not settings, because two machines can each have a folder
with the same path. The finding clears when they name the same id, or when only one of them is left running.
Tried with two real gateways without `shared_dir`: both paid a refund for one session, and the finding was open 1.4 seconds
later (with a checkpoint every 3 seconds; the default is one a minute). With the folder the second refund was refused and the finding cleared.

### Gateways registered apart

Added on 2026-12-24. The platform knew of a copy only when somebody had registered it as one, and forgetting that is the
same mistake as forgetting `shared_dir`. Two gateways of one agent can also be meant: one for payments, one for mail. A
finding for every such pair would be wrong most of the time, and people stop reading those.

What tells the two apart is in the receipts: **a session whose calls went through both.** Then each of them decided
with half of what the session did, whatever they are for. The finding is the same one, says how many sessions of the last
day it was and names one. It clears when both name the same folder, when one stops, or when a day passes without such a session.

- It is found after it happened, where copies are told before. A copy is still better registered as one.
- It is looked for in the newest 5,000 receipts of each gateway, at every sweep (five minutes). With 200,000 receipts at each
  that took 7 ms (median of 15, one Mac), and needs no index of its own.
- The agent needs the same `credential_id` at both, because a session belongs to a credential. The platform does not check that.

Tried with two real gateways, registered apart: both paid a refund for one session, and the finding named it. With the shared
folder the second refund was refused and the finding cleared at the first checkpoint.

## Consequences

- A gateway from before this says nothing about its folder, so a copy that shares counts as one that does not, until
  it is updated. Update the platform first: it refuses a checkpoint with a field it does not know.
- Two gateways of one agent that were registered apart are compared too, since 2026-12-24, but only once a session's calls
  went through both. See below.
- The folder has to be one that supports locks: a local disk, or NFS version 4. If it cannot be written, every gateway
  stops taking calls, as with its own spool.
- The clocks of the machines have to agree to within seconds, as they already do for tokens.
- Sharing took a `get_session` call from 7.5 to 8.7 ms (median, one Mac, local disk, 1,400 calls each).
- A copy that is switched off for good leaves a `checkpoint_missing` finding. Nobody can tell from outside whether that
  was meant.
- If the receipts of a second copy arrive late, a trace can fail first and be `INCONCLUSIVE` after. That needs a session that
  was split between copies.

## Alternatives

- **Redis or PostgreSQL.** Works across networks without a shared disk. It is one more service that has to be up for any
  tool call, for a few hundred bytes per session. The folder needs nothing new. If a disk cannot be shared, this is the
  next step; the interface is one class (`Remembered`).
- **One shared chain.** Every receipt would wait for the slowest gateway, and one key would be in several places.
- **Sticky sessions only.** Enough until a gateway restarts, a balancer changes its mind, or an agent picks the
  session id to get around a limit.
