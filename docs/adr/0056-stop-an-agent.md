# ADR-0056: A person can stop an agent

**Status:** accepted, built 2026-12-29 · **Date:** 2026-12-29 · **Extends:** ADR-0021

## Context

An agent starts to pay refunds nobody asked for, at night. Until now the way to end that was to find the machine its
gateway runs on, change a file there and restart it, or to end the agent's program. The platform saw what
happened and could do nothing about it.

Frameworks for agents ask for a way to contain one quickly, and that the way is tried before it is needed. OWASP
lists it under rogue agents (ASI10).

## Decision

**A person stops an agent on the platform, and its gateways refuse every tool call until a person lets it go on.**

- **The gateway asks.** Every 2 seconds it asks the platform whether its agent is stopped. The platform cannot reach a
  gateway, and does not have to: a gateway may be in a network nothing gets into.
- **A stop is about the agent, not about one gateway.** Copies, gateways registered apart and those registered later all
  hold it.
- **It is not a rule of the policy.** So it also holds in `log_only`, where the policy only takes notes, and before
  the user's token, the approval and the facts are looked at.
- **Every refused call has a signed receipt** (`agent_stopped`), like any other refusal.
- **The gateway confirms it, signed.** Its checkpoint names the stop it holds, how many calls were under way and
  how many have an outcome that is still open. The platform shows a gateway as holding only when it has said so. One that has not is
  shown as not confirmed, with the time it was last heard.
- **What is not known changes nothing.** If the platform does not answer, or answers something else, the gateway stays as
  it is: a stopped agent stays stopped, also after a restart, and a running one goes on.
- **Stopping is easy, going on is not.** An engineer or an automation with a key can stop an agent. Only a
  person who may review releases lets it go on, and names the stop they mean, so that a click on an old page does not end a
  newer one. Both give a reason, and both are in the audit log.
- **The agent does not hear why.** It is told that a person stopped it and that nothing was done. The reason stays on the platform: an
  agent repeats what it reads to whoever it talks to.
- **An agent without a gateway cannot be stopped here**, and the platform says so instead of showing a button that does nothing.

## A call that is under way

A call that has left cannot be called back. Its answer is signed as always, and if none comes it is looked up in the
system of record as before (ADR-0021, ADR-0055), also while the agent is stopped: that only reads. The gateway looks once
more right before a call leaves, so one that was waiting for an approval or a fact does not slip through.

## What it does not do

- **It stops what the agent does, not what it says.** Its program runs on and can still talk to customers.
- **It does not stop calls that go around the gateway** ([ADR-0045](0045-no-way-around-the-gateway.md)). If the last try found a way around, the
  page of the stopped agent says so.
- **It does not undo anything.**
- **It does not wait for a platform that is away.** Whoever wants a stop then ends the gateway's process: without it no
  call goes out.

## Tried

- **How long the agent goes on**, with real processes: three gateways of one agent, called without a pause, stopped and let go on nine times at any moment
  ([scripts/perf/agent_stop.py](../../scripts/perf/agent_stop.py), `scripts/perf/results/agent-stop.json`, one Mac with 8 cores):

  | From the click to | half of the 27 | the slowest |
  |---|---|---|
  | the last call that was still let out | 0.8 s | 2.0 s |
  | the platform showing that the gateway holds it | 0.9 s | 2.8 s |
  | the first call after it was let go on | 0.9 s | 2.1 s |

  No gateway let a call out after it had confirmed.
- **Without the platform.** Its process was killed while the agent was stopped, and one gateway was started anew without it: 8,142 of 8,142 calls were refused.
- **Calls of a running agent are as fast as before**: 0.84 ms inside the gateway with and without it, 7.0 ms with 16 at a time.
- **35 faults planted** in the code, one at a time. The first tests missed six, for example that a call was only caught at the last look and used up the session's one refund.
  Now all are caught.

## Alternatives

- **The platform calls the gateway.** Then every gateway needs an address the platform can reach, and a credential for it.
- **Refuse when the platform has not been heard for a while.** An outage of the platform would then stop every agent. The gateway was built so
  that it does not.
- **Revoke the gateway's key.** That is about who believes its receipts. The calls would go on, unseen.
- **Stop one gateway only.** One forgotten gateway is enough for the refunds to go on.
