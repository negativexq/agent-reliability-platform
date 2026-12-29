# ADR-0052: A key for one agent

**Status:** accepted, built 2026-12-28 · **Date:** 2026-12-28 · **Extends:** ADR-0032, ADR-0043

## Context

A key could be for one use (reading, a pipeline, MCP), and always for every agent of the workspace. The pipeline of the shipping
agent held a key that reads the traces of the refund agent, starts its runs and registers versions of it. A coding agent that was
given one trace to debug could read all others, with text in them that strangers wrote.

OWASP names this as the first risk of APIs: a request that changes the id in it gets the
[object of somebody else](https://owasp.org/API-Security/editions/2023/en/0xa1-broken-object-level-authorization/), because each
endpoint has to remember to check. This API has more than 200 routes. A check that is written into each of them is forgotten in one.

The purpose: a key that is lost, or in the hands of an agent that was talked into something, costs one agent and not all.

## Decision

`agent` beside `use` when a key is created, for the uses `read`, `ci` and `mcp:read`. Two things hold the key, each in one place
(`core/one_agent.py`):

- **A list of routes.** The key works on those and on nothing else, so a route that is added later is closed to it.
- **The rows its request can see.** The database session of the request adds "of this agent" to every query. It does not matter
  whether a handler lists rows, looks one up by its id, or checks an id that came in the body: a row of another agent is not
  found. The answer is the same 404 as for an id that never existed.

What follows from it:

- **A `ci` key of one agent cannot loosen what the agent is measured by.** It registers versions, runs tests and asks the gate. It writes no
  policy, scenario or test suite and does not deploy. Pipelines that keep those in git need a `ci` key without an agent.
- **The gate decides the same, whoever asks.** The release is looked up under the key's limits, and then decided with everything there is.
  Otherwise a narrow key could get a better answer because it does not see what speaks against it.
- Policies stay readable, and so do scenarios, suites and datasets that name no agent. They belong to the workspace.
- A trace that several agents wrote belongs to the agent that began it (ADR-0050). Its key sees the whole trace.

## Alternatives

- **A check in every handler.** Clear to read, and one forgotten check is a leak that no test looks for.
- **PostgreSQL row-level security.** Would hold against raw SQL as well. It needs a second database role, a policy on 40 tables and a
  setting in each transaction, also for all other keys and the workers. The two measures here are enough for the list of routes as it is.
- **One workspace per agent.** Possible today, and then nobody sees the fleet.

## How it was tried

`tests/integration/test_key_of_one_agent.py` gives two agents one of everything and asks with the key of the first:

- all routes on the list, with the ids of the second agent: 404 and none of its ids or names. As lists: only its own, the totals too
- every other route of the API, more than 120: 403
- 17 filters that name the other agent, and every id a pipeline sends in a body
- the same statements by two keys in turn, because compiled statements are cached
- the [two agents in two programs](../../examples/two-agents/README.md), with real processes and a `ci` key of the support agent: the right version passed 6 of 6
  scenarios and four faulty ones failed where their fault is, as with an unlimited key. The refund agent's key saw none of these 31 traces
- a table that is added later without saying whose rows it holds fails a test

14 faults were planted in the code, one at a time. Twelve were caught; the other two (a route to write policies on the list, and spans that
are not held to their trace) got a test each and are caught now.

It found a fault in the first version: SQLAlchemy puts such a condition on the wrong table name when a query joins a table under
another name. The query failed and gave nothing away, but only because the other name was not in it. `_Own` corrects that.

Cost, median of 60 requests on a test database with little in it: 1 to 5 ms more per request (agents 8.4 → 10.9 ms, runs 10.8 → 15.4, one trace
6.9 → 8.4), and nothing for all other keys.

## Consequences

- Raw SQL is not held by the session. The routes on the list use it only with ids that were looked up before. A new route that goes on
  the list has to be looked at for that.
- Sessions, gateways, receipts, experiments and the audit log are not on the list, so such a key cannot read them, not even its own agent's.
- MCP tools that need them answer that the key cannot do this.
