# ADR-0028: Several conversations at once against one sandbox

**Status:** accepted, amended by [ADR-0029](0029-hold-a-write-until-the-others-are-there.md) (holding a write) · **Date:** 2026-12-21

## Context

Two customers' messages, or one customer on two channels, can reach an agent together. Both
conversations see an order as refundable, both pass the check, and the order is refunded twice.
A test with one conversation never finds this, and the platform could not describe another one:
an execution was one conversation, and one id named both the conversation and its sandbox.

## Decision

- **A scenario may hold `conversations`** (2 to 10, each with an id and steps) in place of `steps`
  or `simulation`. The sandbox is reset once, every first message is sent at the same moment
  (`start: together`), each conversation goes on by itself, and the state is read once at the end.
  All of it is one execution with one trace: it takes one execution slot (ADR-0023), gets one
  verdict and counts as one try.
- **The sandbox has its own name.** `{{sandbox.id}}` (SDK: `request.sandbox_id`) is the id that was
  reset; `{{session.id}}` is the conversation. With one conversation they are equal, so existing
  agents see no change. A version whose sandboxes are kept per id and whose request does not carry
  `{{sandbox.id}}` is not run: its conversations would each work on a sandbox of their own, and
  the test would pass without two of them ever meeting. The execution is INCONCLUSIVE and says so.
- **A race that did not happen was not tested.** Every such scenario gets a required
  `conversations_overlapped` check, unless it has its own. A conversation's window runs from its
  first tool call to its last (or between the tools the scenario names as `check` and `write`).
  When no two windows overlap, the try is INCONCLUSIVE. A failure stays a failure either way.
- **Checks judge the whole or one conversation.** State is shared, so state checks see every
  write. A check that reads one reply or the order of steps has to name its `conversation`; without
  one it is refused when the scenario is saved.
- **Making the window wide is the Chaos Lab's job.** A `slow_response` on the write keeps the gap
  between check and write open; no separate scheduling was added.

## Consequences

- The first messages leave the platform together, but what follows is up to the network and the
  agent. Repeats and the overlap count in the run summary say how often the race was real.
- The overlap is read from the agent's own spans (`self_reported`). An agent without a trace
  cannot show one; its scenario may set `required: false` on the check.
- A race inside an agent that handles one request at a time cannot show, and does not exist.

## Alternatives considered

- **Two executions sharing a sandbox.** Resets, slots, retries and verdicts are all per
  execution; every one of them would have needed an exception.
- **Counting on repeats alone.** Many passing tries read as evidence when none of them raced.
- **Controlled interleaving** (pause one conversation at a chosen tool call). Finds a race every
  time, but needs a hook in every agent or its backend; the delay needs none.
