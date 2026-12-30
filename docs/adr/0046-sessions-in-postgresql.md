# ADR-0046: What a session did, in PostgreSQL

**Status:** accepted, built 2026-12-24 · **Date:** 2026-12-24 · **Extends:** ADR-0041

## Context

[ADR-0041](0041-several-gateways-one-session.md) lets the gateways of one agent share a folder. That works on one machine. On
several it needs a network disk whose file locks work, which many clouds do not offer, and nothing says so when they do not. The
files are also written without a flush: a power loss can take the last calls with it.

The state is small, but it is what a limit rests on. If it is lost, or read by two at once, "one refund per conversation"
becomes two.

## Decision

`shared_db: env:NAME` names a PostgreSQL database instead of `shared_dir`.

- **One transaction per decision.** One statement makes the session's row or locks it, and returns what is in it *after* the wait. The
  gateway decides, writes, commits. The call goes out after the commit. Two gateways cannot both be first.
- **Durable before it counts.** `synchronous_commit` is turned on if the server has it off.
- **It fails closed, per call.** If the database does not answer, nobody knows what the session did, so the call is refused
  (`503 sessions_unavailable`). The gateway goes on and the next call asks again.
- **It errs on one side.** When the answer to a commit is lost, the call is refused though it may have been counted. A
  refund can be missing its turn; it cannot get two.
- **Nobody holds a session for long.** A gateway that hangs is cut off after five seconds, another waits two (`503 session_busy`).
- **The same contents as the files.** No argument, no answer, no customer: counters, hashes of idempotency keys, and which
  kinds of data were seen. The session's id is hashed. Used DPoP proofs are there too.
- **The database's clock** decides what is idle, so the machines need not agree.
- **Which store it is** goes into the signed checkpoints, as with the folder. Two copies that name different ones open
  `sessions_not_shared`.

It is an extra, `agentrel-gateway[postgres]`. One gateway needs none of it, and two on one machine are fine with the folder.

## Measured

Three gateway processes on one Mac (8 cores), PostgreSQL 17 in Docker, [scripts/perf/shared_sessions.py](../../scripts/perf/shared_sessions.py).
Each of 300 sessions asked all three for its one refund at the same moment. The demo backend's own checks were off.

| | sessions with 3 refunds | with 1 | with 0 |
|---|---|---|---|
| each for itself | **300** | 0 | 0 |
| a shared folder | 0 | 300 | 0 |
| PostgreSQL | 0 | 300 | 0 |
| PostgreSQL, killed five times during the race | 0 | 300 | 0 |

In the last row the database was ended with SIGKILL and started a second later, and the agents asked again after a 503. They got 1,312 of
those. No session was refunded twice and none was left without.

What it costs, for a call that only reads:

| | one at a time, median (p95) | 16 at a time, median (p95) | calls/s at 16 |
|---|---|---|---|
| each for itself | 6.4 ms (8.6) | 42 ms (77) | 315 |
| a shared folder | 6.5 ms (9.3) | 43 ms (84) | 313 |
| PostgreSQL | 8.2 ms (11.2) | 50 ms (95) | 271 |

So about 2 ms a call with the database next door. A database in another zone adds two round trips and more. The load came from the
same machine, so read the last column as a comparison and not as what a gateway can do.

## Consequences

- **The database is now in the way of every tool call.** Run it as such. When it is away, no tool is called.
- **A failover was not tried.** With asynchronous replicas the new primary can lack the last commits, and then a session can get
  a second turn. Use a synchronous replica if that matters.
- **A pooler in transaction mode does not work** (PgBouncer): the gateway sets its limits per connection.
- Each gateway opens up to ten connections, and since [ADR-0072](0072-a-gateway-that-runs-for-long.md) one more to see if the database is there.
- What one gateway knows alone stays there: its chain, its spool, its calls of unknown outcome, and facts about the customer. A machine
  that is lost loses the receipts it had not sent. Balance on `X-Session-Id` as before.
- Use a database of its own, or at least an account of its own. The gateway makes three tables, or finds them made
  ([SQL](../guides/tool-receipts.md#sessions-in-postgresql)). Do not give it the platform's account.

## Alternatives

- **Redis.** The usual answer, and faster. By default it can lose the last second of writes, and a failover can lose more. Both
  are a second refund. PostgreSQL is already here.
- **Asking the platform.** Then a tool call would wait for the platform, which is meant to be able to be away.
- **Optimistic writes with a version.** Fewer locks, but the loser has to decide again, and the policy may have read a fact by then.
- **Only sticky sessions.** Holds until a gateway restarts or the balancer changes its mind.
