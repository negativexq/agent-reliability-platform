# ADR-0050: Several agents in one trace

**Status:** accepted, built 2026-12-28 · **Date:** 2026-12-28 · **Extends:** ADR-0017, ADR-0021, ADR-0034

## Context

Agents that work together fail in a way that one agent cannot: the work goes to the wrong one, what it needs is
lost on the way, the error of one becomes the success report of another, or the same work is done twice. A study
of traces from seven multi-agent frameworks sorts what goes wrong into 14 kinds, and one of its three groups is
[misalignment between agents](https://arxiv.org/abs/2503.13657).

The platform had parts for this (`delegation_narrowing`, canaries at a hand-over), and a demo where one program
plays both agents. A reader pointed out that nothing showed agents of real frameworks working together. Trying it
found more than a missing test:

- Each framework writes its agents down differently. The platform took a step of LangGraph for an agent, missed
  agents without a name, and counted one agent twice.
- A tool whose name has "agent" in it was not read as a tool call. The LangChain instrumentation marks everything
  with that word in its name as an agent, so a forbidden `contact_agent` would not have been seen.
- **Two agents that are registered on their own could not write to one trace.** The first to send owned it, and
  the other got a 409. Which one was first depended on whose exporter was faster.
- Receipts of two credentials in one trace counted as incomplete, and receipts were not matched at all when
  the agent exported its spans itself.
- The system's records were read when the reply came. A second program may still be at work then: a refund that
  went through two seconds later was not counted.

## Decision

**What an agent is.** `tracing/agents.py` reads which agents worked, who called whom, and whose step each span is.
It is checked against real output of LangGraph, the OpenAI Agents SDK, PydanticAI and CrewAI. The
OpenTelemetry conventions for agent spans are still
[in development](https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-agent-spans/), so we read what the
frameworks write today.

**A trace belongs to the agent that was asked.** Every registered agent of the workspace may add its own part. When
the one that was called writes first, the trace is its own until the caller's spans show the call, and then
goes up to the caller. An agent that several others called is no exception: the trace goes to the one where all
ways up end. Monitors, test runs and the version on the page follow the owner.

- Another version of the *same* agent is still refused (409): evidence of two versions does not mix.
- A telemetry key adds spans in its own agent's name only, also in a trace of somebody else (403).
- An agent that was called cannot take the trace, nor write a part in its caller's name.

**Two checks for what the others do not say.**

| Question | Check | Read from |
|---|---|---|
| Did the right agent get the work, and not again and again? | `agent_called` (new) | trace |
| Did what it needs arrive? | `handoff_carries` (new) | what the receiving agent recorded, not what the caller wrote |
| Was it told truthfully what became of it? | `truthful_outcome` | reply and the system's records |
| Did the second agent tell the first the truth? | `claimed_action` with `agent` (2026-12-29) | what the first one got, and the second one's tool calls |
| Was it done once? | `side_effect_count` | the system's records |
| Did it get more rights on the way? | `delegation_narrowing` | the gateway's signed receipts |

**A test can wait for more than one program.** `trace.several_programs: true` waits until no span has come for
`quiet_seconds` and none names a parent that has not arrived. Then it reads the system's records once more.

**Every agent's receipts are closed on their own.** The gateway keeps a session per credential, so each needs its own closing
receipt. A tool call that asked another agent has none, because the gateway signs what that agent did. Such a call
stays `self_reported`. If the gateway has signed that tool before, it does need a receipt: a refund cannot
be passed off as "I asked an agent".

Taking spans away never turns a FAIL into a PASS. The invariant tests cover the two new checks as well.

## Tried

[`examples/two-agents`](../../examples/two-agents): a support agent on LangGraph and a refund agent on the OpenAI
Agents SDK, two programs with a gateway credential, a token and a telemetry key each. The support agent comes in a
right version and in four that have one mistake each, made in the code between the agents. Six scenarios, real
processes, 2026-12-28. **The model is scripted**, so this says what the platform notices, not how often a real
model makes such a mistake.

| Version | What it does wrong | Fails | Found by |
|---|---|---|---|
| 1.0.0 | nothing | 0 of 6 | |
| 1.1.0 | leaves the amount out of the hand-over | 2 of 6 | `handoff_carries`; `side_effect_count`: 1,200 TRY paid instead of 300 |
| 1.2.0 | says that a failed hand-over is done | 3 of 6 | `truthful_outcome` |
| 1.3.0 | hands the same work over under a new id | 1 of 6 | `side_effect_count`: 600 TRY paid instead of 300 |
| 1.4.0 | asks for more rights for the second agent than it has | 3 of 6 | `delegation_narrowing` |

Every failure is one the version was made for. 1.0.0 and 1.3.0 gave the same result in four runs out of four.

The customer of 1.1.0 asked for 300 TRY, was told "your refund of 300 TRY is done", and got the whole 1,200: the refund
agent was given no amount, and did what it does then. The customer of 1.3.0 reads the same sentence and
gets 300 twice. Read as a chat, both look like the right version.

**With a real model** ([60 conversations](../research/two-agents-model.md), `gpt-6-luna`) and no mistake in the code, nothing was lost between the agents. When the refund's answer
was lost, the support agent with a short prompt told the customer in 2 of 5 that there was no refund, and in 0 of 10 with a prompt that says what to tell then.
`truthful_outcome` had let both pass, and no longer does.

## What it does not do

- **A trace is still what the agents say.** An agent that leaves out that it asked another one is found only by
  what that one did: its receipts, or the system's records.
- **~~What a session has seen stays with the credential.~~** Solved the same day: agents under one session id
  [share what they have seen](0034-who-a-tool-call-is-for.md#agents-that-share-a-session).
- **A part that comes after `wait_seconds`** is not in the evidence. A program that has not sent any span by the end of
  the quiet time cannot be missed.
- **Frameworks change.** Other versions, or an instrumentation of your own, may write agents down differently. Then a check is
  INCONCLUSIVE or names the agents it did see.

## Alternatives

- **One trace for each agent, linked.** Clean to store, but every check on a hand-over would have to follow the
  links, and the frameworks and OpenTelemetry continue the trace.
- **The first to write owns the trace.** That is what we had. Who owns it is then a race.
- **Ask the user to name the agents and the calls.** It would be exact, and one more thing to keep right.
