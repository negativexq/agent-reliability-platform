# ADR-0029: Hold a write until the others are there

**Status:** accepted · **Date:** 2026-12-22 · **Amends:** [ADR-0028](0028-several-conversations-at-once.md)

## Context

ADR-0028 starts several conversations together and widens the gap between check and write with a
`slow_response`. Whether they collide is then up to timing. With a delay of 50 ms the demo race
is gone when one conversation is 80 ms late. With a real model, whose calls take a different time
every time, 10 of 26 tries raced. The rest cost the same and proved nothing.

ADR-0028 rejected controlled interleaving because it needs a hook in every agent or its backend.
The sandbox backend already has one: the fault endpoint.

## Decision

- **A new service fault, `wait_for_others`.** The service holds a matching request until `wait_for`
  conversations (default 2) have sent one, then processes them all. Put on the write, it means
  that every conversation has done its check before any of them has written.
- **The write is the meeting point, not the check.** The backend does not need to know which read
  is "the check", and the agent does not change.
- **It never waits for ever.** After `delay_ms` (default 2000) it goes on alone, and holds nobody
  who comes later. The try then has no overlap and stays INCONCLUSIVE, as before.
- **A retry is not another conversation.** When the agent passes a conversation id on
  (`X-Conversation-Id` in the demo), requests are counted per conversation.
- **`conversations_overlapped` stays the judge.** It reads the agent's trace, so a sandbox that
  claims a meeting that did not happen changes nothing.
- A rule that waits for more conversations than the scenario has is refused when it is saved.

## Consequences

- Fewer tries are needed: the demo race shows in every try, also when one conversation starts a
  second late.
- The longest wait has to be shorter than the agent's own timeout, or the agent gives up first.
- An agent that handles one conversation at a time, or locks the order before checking it, never
  meets: the wait runs out and the try is INCONCLUSIVE.
- A conversation that decides not to write cannot be made to. With a real model that was the
  limit, until the request left it nothing to ask back
  ([measurements](../research/concurrent-conversations.md#holding-the-first-refund-with-a-real-model)).
- A sandbox has to implement the fault. One that refuses it leaves the try INCONCLUSIVE with the
  reason, and its scenarios can keep `slow_response`.
