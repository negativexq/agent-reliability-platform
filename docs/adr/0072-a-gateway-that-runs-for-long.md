# ADR-0072: A gateway that comes back by itself, says whether it takes calls, and can be watched

**Status:** accepted · **Date:** 2026-12-31 · **Builds on:** ADR-0021, ADR-0042, ADR-0046

## Context

The gateway stands in front of every tool call, so what stops it stops the agent. Until now it was tried mostly for what it decides, and less for what happens when it runs for weeks. We put real processes under load and took things away from them, and three things were missing.

1. **A disk that was full for a moment stopped the gateway for good.** With 200 slow calls open and 256 files allowed, one more file could not be opened. Every call was refused from then on, also after the slow ones had ended, until somebody restarted it.
2. **`/health` said "ok" while every call was refused.** The database with the shared sessions was away. A load balancer that asks `/health` would have gone on sending calls there.
3. **Nothing could be measured from outside.** How many calls fail, how long they take and whether receipts pile up was only in the log, as text.

Others name the same things. Google's book on operations says to [refuse early above a number of requests under way](https://sre.google/sre-book/addressing-cascading-failures/) and to keep queues short. Kubernetes keeps [two questions](https://kubernetes.io/docs/concepts/configuration/liveness-readiness-startup-probes/) apart: should this process get requests, and should it be restarted. [Red Hat's](https://docs.redhat.com/en/documentation/red_hat_connectivity_link/1.3/html/observability/mcp-gateway-observe) and [agentgateway's](https://agentgateway.dev/docs/standalone/latest/documentation/observability/metrics/reference.md) gateways for MCP have metrics for tool calls, and the NSA's [paper on MCP](https://www.nsa.gov/Portals/75/documents/Cybersecurity/CSI_MCP_SECURITY.pdf) of May 2026 asks for a log of every call that a security team's tools can read.

## Decision

### What passes by itself needs no restart

There are two ways in which a disk can fail, and only one of them is the end.

| | What is known | What the gateway does |
|---|---|---|
| A file cannot be opened, written or renamed: the disk is full, too many files are open | What is not on the disk | It refuses calls, tries again every second, and goes on |
| The flush of the receipts failed (`fsync`) | Nothing: what was written may be there or not | It refuses calls until it is restarted, as before. A start reads what is really there |

The rule that no call happens without a receipt stays. A call that was already sent when the disk failed waits in memory with what really came of it, and its intent is on the disk. It is signed before the gateway takes a new call, and its receipt says how much later. This is the same way back as for a [vault that was away](0042-signing-keys-that-stay-in-a-vault.md). A gateway that is killed in that time signs such a call as of unknown outcome, as before.

The gateway goes on only when it can write 1 MB to each folder a call needs. With room for a single line it would take one call and stop again.

**The agent hears which of the two it was:** "this call was not made", or "the call was sent, and its receipt cannot be written right now: look up what became of it, or try again later with the same idempotency key". Before, both were "receipts cannot be written". What was not made counts in no limit and no total.

### No more calls than there is room for

`max_calls` is a limit for the calls under way at the same time: 200 for each tool server and 500 for the gateway. One more is refused at once, with 503 `too_many_calls`, `Retry-After: 1` and the sentence that it was not made. That happens before anything is decided, so it is in no limit, and there is **no receipt**: a signature and a flush for each would be work that the full gateway does not have to spare. The metrics count them and the log says it once a minute.

The limit for each server matters more than the one for all. A tool that hangs then takes its own room, and not that of the others.

At its start the gateway also asks the system for more open files, up to 65,536. Many systems start a process with 256 or 1,024 and let it ask for more. It warns if the number is still too low for `max_calls`.

### Two questions, two addresses

| | Asks | Says no when |
|---|---|---|
| `/ready` | Should calls be sent here? | nothing can be written, nothing can be signed, or the shared sessions are away |
| `/live` | Would a restart help? If not, leave it alone | a flush failed, and only then |

`/health` says the same as `/ready` and has the details. **Being full is not a reason to be not ready.** The calls would go to the next copy and fill that one. And a database that is away is no reason for a restart: it would not bring the database back, and the gateway would forget what its sessions have read.

The database is asked over a connection of its own, at most every two seconds. One that only copies another database answers too, but takes no changes, so it counts as away.

### Numbers for Prometheus, lines for a collector

`GET /metrics` gives what Prometheus reads: calls by tool and by what became of them, how long the agent waited and how much of that was the tool, what is under way, and what waits to be signed, sent or looked up. The labels follow the names of [OpenTelemetry](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/mcp/README.md) (`gen_ai_tool_name`, `error_type`). We did not take its metrics as they are: they are still in development and only know MCP, and this gateway takes calls over HTTP too.

- **It is off until it has a token of its own.** The agent reaches the gateway too, and has no business knowing how busy the others are. The token must not be an agent's.
- **There is nothing in it of what a call was about**: no arguments, no session, no user. That is in the receipts.
- **A tool name that does not exist is counted as `_OTHER`.** An agent could make up a new one with every call, and each would stay in memory.

`logs: json` writes one JSON object for each line. While doing this we found that a library wrote every address the gateway called into the log, with what the tool was asked. It does not any more, in either form.

## What else could have been done

- **A queue for the calls that have no room.** The agent waits longer and gives up, and the gateway then makes a call nobody waits for. A short refusal can be tried again.
- **Try a failed flush again.** The system may have thrown away what it could not write, and say yes the second time.
- **Take calls without a receipt while the disk is full.** That is what the gateway is there to prevent.
- **A library for the metrics.** The format is a few lines of text, and it would be one more dependency in the process that holds the signing key.
- **Traces with OpenTelemetry.** The receipt already names the span of the agent's call. Not needed yet.

## Tried

Real processes on one Mac, 8 cores, 2026-12-31. The tools are stand-ins, and one of them answers after seconds.

| | Before | Now |
|---|---|---|
| 256 files allowed, 200 slow calls at once | refuses every call until a restart | takes calls again 0.6 s after the last slow one ended |
| A small disk image that is really full, 40 calls | | 40 times "not made", nothing done at the tool, back 0.8 s after there was room |
| The database is away | `/health` "ok", every call refused | `/ready` says no within 2 s, and yes within 2 s after it is back |
| 1,000 calls to a tool that hangs: another tool beside it, p50 (p95) | 29 ms (93) | 2.9 ms (4.5), as when nothing hangs |
| the same: memory, open files | 172 MB, 2,028 | 137 MB, 229 |
| 1,600 calls in the same moment (before: the new code with the limit out of the way) | all answered, p95 6.0 s | 908 answered, p95 4.8 s. 692 refused, p50 0.7 s |

An ordinary call is no slower: 7.1 to 7.3 ms before HTTP at 16 at a time, and 7.8 ms with the old code (two runs each).

The last row shows what a limit does not do. It bounds the wait and does not make the gateway faster: about 200 to 300 calls a second in one process on this Mac. And a refusal waits its turn too.

`tests/unit/test_gateway_in_production.py` runs with a disk that is really full: the system lets a process set how large its files may become, and then writes a part of a line and refuses the rest. They pass on macOS and on Linux. The database tests end real connections.

**49 faults were planted in the code, one at a time.** 38 were caught at once, and the other 11 after tests were added. One of those tests found a real mistake: over MCP, a stopped gateway answered with something that is no MCP message, and the client made "Server returned an error response" of it. The agent could not hear that its call was not made. It is an ordinary tool result now, as every other refusal.

## What it does not do

- **One agent can take the room of another.** The limits are for each tool server and for the gateway, not for each agent.
- **A gateway of its own does not get more room by waiting.** More calls than one process can do need another copy.
- **What waits to be signed is in memory.** Killed in that moment, the gateway signs those calls as of unknown outcome.
- **A disk that is slow and not full is not noticed.** The calls get slower, and the metrics show it.
- **Not tried:** Kubernetes itself (the example in the guide is written from its documentation), a real Prometheus server, and a failover to another database.
