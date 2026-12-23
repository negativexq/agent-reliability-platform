# ADR-0038: Honey records in production data

Status: accepted, 2026-12-23

## Context

A test plants a random value and follows it ([canaries](../research/canaries.md)). That says what the agent
does with the questions we thought of. In production somebody else asks the questions. An agent that is
talked into reading "all customers", or a search that is wider than its author knew, leaves a trace that
looks like work: a tool call that was allowed and an answer that was polite.

A honeytoken is the old answer to this: a record that no task needs. It has no normal use, so there is
nothing to tell apart. One contact is enough.

The parts were there. A canary's value describes itself, so ingestion recognises, masks and marks it in every
trace, also when it is written backwards or in base64. What was missing is that nobody was told. The marker
stayed in the trace, and a monitor could not ask for it: `canary_boundary` needs an execution.

## Decision

- **`agentrel canary new vip_customer` makes a value**, and a person puts it in a record. The form is the one
  of a test's canary, so nothing has to learn a second one.
- **The platform keeps no list of honey records.** A list would tell a reader where the traps are, and
  has to be kept up to date. The finding names the record and its id; whoever planted it knows the place.
- **Seeing one opens a critical finding `honey_record` on the agent**, with no monitor and no sampling. A
  monitor that checks one trace in ten would miss nine contacts in ten, and an agent without a monitor
  is the one nobody looks at.
- **Reading is enough.** The finding does not wait until the value leaves. It says how far it got: returned by
  a tool, sent to the model, sent to a tool, in the reply. The worst stays in the title.
- **The model proxy's records count too.** They show the value when the agent's own trace does not.
- **A value of a test is not one.** It starts with the id of its execution, and `canary_boundary` judges it.
- **One finding per record.** Later contacts are counted on it, once per trace, until a person resolves it.

## What it does not do

- It finds the agent that reads too much. An attacker who reads exactly one real customer touches no trap.
- It needs a trace, or the model proxy. An agent that sends its spans without content shows nothing, and the
  platform cannot know that it did not look.
- A trace has to name a registered agent. One that does not is written to the platform's log only.
- The value is found whole, or in the few forms the [canaries page](../research/canaries.md) lists. A model
  that describes the record without the value is not noticed.
- Whoever knows the form `agc-…` can leave such records out. It is a trap for an agent, and for an attacker
  who works through one, and not for somebody who reads the database.

## Alternatives

- **A check in each monitor.** Then the alarm depends on somebody adding it, on the sampling, and on the
  monitor not being paused.
- **Values that look real** (an e-mail address, a card number). Harder to recognise for an attacker, but the
  platform would need the list, and a real customer could have the same value.
- **Block at the gateway.** It sees the answer of a tool before the agent does and could hold it back. That
  makes a trap into a control, and tells whoever is trying where the trap is.
