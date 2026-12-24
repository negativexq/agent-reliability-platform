# ADR-0045: No way around the gateway, tried and not declared

**Status:** accepted, built 2026-12-24 · **Date:** 2026-12-24 · **Extends:** ADR-0016, ADR-0021

## Context

Everything the gateway does holds only for calls that go through it. An agent runs code, and it is talked to by people
and by the documents it reads. If it can open a connection to the refund service, a policy in front of that service is
a suggestion.

Two things were wrong:

- **The local deployment gave every agent the whole network.** Tried on this Mac: a deployed container connected to the
  database on the host and to an address on the internet.
- **Nobody checked.** `enforced: true` on a route is what the operator says about the upstream. A release policy could
  ask for it, and got a declaration as evidence.

And one was weak: the capability token that an upstream checks was made with a key that both sides hold. A backend that
can check such a token can also make one, and so can whoever breaks into it.

## Decision

**A tool is behind the gateway if one of two things was seen:**

| | What it takes | Who has to change |
|---|---|---|
| The network is **closed** | the agent cannot connect to the upstream | the operator's network |
| The upstream **refuses** | a call without the gateway's token is refused, and the same call with one is taken | the upstream |

Either is enough. The second one alone still leaves the agent a way to everything that asks for no token, so
the first is better where it can be had.

**It is tried at the agent's own place.** Only there is the answer true. `agentrel-gateway probe` runs in the agent's
network, asks the gateway which addresses to try, and opens and closes a connection to each. It sends nothing. The gateway:

- names only addresses it can reach itself. A closed door says nothing if the house is empty: an upstream that is down
  counts as *unknown* and not as closed;
- sends the refusal test itself, once without a token and once with one. An upstream that refuses both has shown nothing;
- signs the result into its next checkpoint, so the platform has it with a time and a signature.

The probe has a token of its own, which the agent must not have. Otherwise the agent could report its own cage as locked.

**The local deployment can close the network.** With `isolation` the container joins one internal Docker network. That
network has no way out, and Docker publishes no port from it, so a second small container forwards the one port. Each
deployment is then tried, and one that finds a way around is `UNHEALTHY`.

**The platform acts on it.** A way that was found opens the finding `bypass_possible` (high), which clears when a later
try finds none. A policy can ask for more than a declaration with `evidence.require_tested_boundary`. A try counts for
seven days (`AGENTREL_BOUNDARY_MAX_AGE_S`), because networks change without telling anyone.

**A backend can check a token without being able to make one.** With `token_key_file` the gateway signs tokens with Ed25519
(`v2`) and the backend gets the public key. The shared key (`v1`) still works. A backend takes only the kind its
key is for, so nobody can choose the weaker one for it.

## Tried

On Docker 29.7 with real containers and stand-in images:

| | host's database | the internet | the agent answers |
|---|---|---|---|
| as before, a published port | reached | reached | yes |
| with `isolation` | not reached | not reached | yes |

Swapping to the next version works, a missing helper image leaves the old version serving, and so does going back.

## Consequences

- **It is a try, not a proof.** It covers the addresses the gateway knows and those in `also`. A service nobody named is not
  tried. List `1.1.1.1:443` there: an agent with the internet can reach most things.
- A closed network also closes the way to the model. Let the agent reach it through the
  [model proxy](../guides/model-proxy.md) on the same network.
- DNS is not tried. A name server that answers for the outside can carry data out slowly.
- On Linux the host itself can be reached from an internal network, at the network's gateway address. Make the network
  without one ([how](../guides/deployments.md#an-agent-that-reaches-only-its-gateway)). On a Mac the host was not reachable.
- On Kubernetes the same probe runs in the agent's pod. The guide has a NetworkPolicy for it. **It was not tried on a
  cluster**, and a cluster whose network plugin ignores such policies accepts it and does nothing. That is what the probe is for.
- An agent and a tool on the same internal network reach each other. Put only the gateway on it.
- Update the platform before the gateway: an older one refuses a checkpoint with `boundary`.

## Alternatives

- **An HTTP proxy in the agent's environment.** Libraries may ignore it, and code that wants out will.
- **Firewall rules inside the container.** They need a privilege that whoever controls the agent could use to lift them.
- **Mutual TLS to every upstream.** The best answer to *who calls*, but each upstream has to take part. The token asks for less
  and also says which call was allowed.
- **A service mesh.** Good where there is one. It is no reason to ask for one, and it would still have to be tried.
- **Trying from the platform.** It sits elsewhere in the network, so its answer would be about itself.
