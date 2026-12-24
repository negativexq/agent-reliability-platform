# ADR-0048: One caller cannot take the API from the others

**Status:** accepted, built 2026-12-24 · **Date:** 2026-12-24

## Context

Sign-in and MCP had limits, the rest of the API had none. A script that loops, or a leaked key, could keep every thread
busy, and everybody else waited behind it.

The usual answer is so many requests a minute. It misses the real cause: forty slow reads at once hold every thread there is, before
any limit per minute is reached.

## Decision

A caller is an API key or a console session. Each has two limits, on each API process:

- **4 requests at once** (`AGENTREL_API_CONCURRENT_REQUESTS`). The next ones **wait their turn**; they are not refused. After 30
  seconds, or with more than 200 waiting, the answer is 503 with `Retry-After`.
- **1,200 requests a minute** (`AGENTREL_API_REQUESTS_PER_MINUTE`), then 429 with `Retry-After`. The CLI waits that long and goes on.

0 turns either off. **Traces, receipts and model proxy reports are not counted per minute.** Some exporters drop what is answered with 429,
and evidence must not get lost because an agent has a busy day. They wait their turn like everything else.

MCP requests keep their own limit, and an MCP request takes no turn itself. Its tools call the API, and one that held the last turn while it
waited for another would wait for ever.

## What it does

One API process and a database with 500,000 spans. One person reads the console's pages one after the other, while 40 clients
read with another key without a pause (`scripts/perf/fair_use.py`, [results](../../scripts/perf/results/fair-use.json)):

| At once | The person, p50 | p95 | The busy key, requests/s | Traces sent with one key alone, requests/s |
|---|---|---|---|---|
| no limit | 510 ms | 752 ms | 84 | 146 |
| 16 | 190 ms | 286 ms | 83 | 148 |
| 8 | 86 ms | 151 ms | 84 | 156 |
| **4** | **41 ms** | **111 ms** | 81 | 152 |

Without the busy key the person waits 15 ms. The busy key loses nothing that could be measured: one process does no more at once anyway, so its
requests waited inside before and wait outside now.

## Consequences

- Each process counts on its own. With four of them a caller gets four times as much. A shared count would cost a write for each request.
- A request without a credential is not counted. It is refused after one look at the database, and a flood of those is for the proxy in
  front. So is somebody with a thousand keys, though making keys takes an account.
- Four callers at full speed together still slow each other down. This shares the API fairly; it does not make it bigger.

## Alternatives

- **Only a limit per minute.** The forty clients above reach 1,200 after 14 seconds, and until then everybody waits. Forty that ask for
  something that takes three seconds send 800 a minute and never reach it.
- **Refuse what is over the limit at once.** The console opens a page with several requests at once. It would have to learn to try again.
- **Leave it to the proxy.** It is the right place for a flood from outside. It cannot tell one key from another without knowing how the API
  reads them, and the setup in this repository has no proxy that is required.
