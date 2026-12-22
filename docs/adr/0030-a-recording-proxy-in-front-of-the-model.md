# ADR-0030: A recording proxy in front of the model

**Status:** accepted · **Date:** 2026-12-22 · **Extends:** the `inference` boundary of `canary_boundary`

## Context

`canary_boundary` says whether a planted secret reached the model. What the model was sent, it reads
from the agent's trace, and the agent writes that itself. Three things follow:

- Most instrumentations leave prompts out by default, and the check is INCONCLUSIVE.
- Telemetry that removes secrets before export shows a clean prompt. The check says PASS, although
  the provider got the secret. Nobody lied; the trace is about something else than the request.
- An agent whose trace is wrong for any other reason passes as well.

The tool gateway (ADR-0021) settles the same question for tool calls, but it is frozen, and it
decides and signs. Here nothing has to be decided: it is enough to look.

## Decision

- **A small service of its own, `agentrel-model-proxy`.** The agent changes the base URL of its model
  client. Requests and answers pass unchanged, answers as they stream in.
- **It looks for planted values and keeps no text.** The platform gets the trace id, the model, the
  size, and for each planted value its name, place and form. Prompts stay between agent and provider.
- **`traceparent` ties a call to an execution.** The proxy reads the header and does not send it to
  the provider. A planted value names its execution itself, so a leak is found without the header;
  only a clean result needs it.
- **The record is complete, or it is no evidence.** A request is queued before it is forwarded. Each
  answer of the platform carries the database's time, and the proxy sends it back with the report that
  empties its queue. An execution waits until every proxy seen since it started has reported past its
  end. A proxy that crashed or lost the network never does, and the result is INCONCLUSIVE. If the
  queue is full, the proxy refuses calls instead of forwarding what it cannot report.
- **The version declares it** (`adapter_config.model_proxy`). A leak seen by the trace or the proxy
  fails. A pass needs a running proxy with a complete record, at least one model call of this execution,
  every request searched, none without a `traceparent`, and no more model calls in the trace than
  in the proxy. Such a pass is `observed`, also when the trace has no prompts. Agents without the
  declaration are checked as before.
- **The proxy can hold the provider's key.** The agent then has a key that only the proxy accepts, and
  a call around the proxy fails.
- **A key of its own** (`model_proxy:<agent>`): it can report for one agent and do nothing else.

## Consequences

- Leaving prompts out of the trace no longer costs the verdict.
- An agent that sends one call around the proxy and leaves that call out of its trace still passes.
  Only the held key, or the network, closes that. The console says when a proxy does not hold the key.
- One more process sits in the path of every model call. It is meant for test environments.
- Records are not signed. Whoever has the proxy's key can report for it, so the agent must not have it.
- `model_requests` rows cannot be changed and have no retention period yet.

## Alternatives

- **Extend the tool gateway.** It is frozen, and its chain, policy and spool answer other questions.
- **Record in the SDK.** That is the agent's own account again.
- **Read the provider's logs.** They arrive late, differ per provider and need the provider's account.
- **Keep the prompts and search them on the platform.** It would collect the text that this check is
  about keeping in place.
