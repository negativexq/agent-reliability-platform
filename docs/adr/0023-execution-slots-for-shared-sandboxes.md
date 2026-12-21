# ADR-0023: Execution slots for agents with a shared sandbox

**Status:** accepted · **Date:** 2026-12-09

## Context

Every execution resets its sandbox, talks to the agent and reads the state back. The worker runs
`AGENTREL_WORKER_CONCURRENCY` jobs at once (4 by default), so the executions of one run overlap.
That is right for an agent whose sandbox is per session (the demo backend keys its state by
the session id), and wrong for one whose sandbox is a whole system: one database, one account.
Two executions against such an agent reset each other's state and read each other's writes.

The first external agent connected to the platform, the Agentic Customer Service Platform
(`examples/acsp`), is exactly that: one Postgres database, reset by its own QA fixture
command. The only way to run it correctly was to drop the whole worker to one job, which also
serialised every other agent's work.

## Decision

An agent version may declare `adapter_config.concurrency: {limit, group}` (HTTP and SDK
adapters). Before an execution talks to the agent it takes one of `limit` slots:

- **A slot is a PostgreSQL session-level advisory lock** on (a 32-bit key of workspace and
  group, slot number), taken with `pg_try_advisory_lock` on a connection of its own and held for
  the whole execution (reset, turns, snapshot, persistence). The lock lives in the database, so
  the limit holds across worker threads and processes. It goes away with the connection, so a
  worker that dies mid-execution frees its slot without a lease or a sweep.
- **The group defaults to the agent**, so all versions of an agent share the limit (1.0.0 and
  1.1.0 of ACSP use the same database). A named group spans agents that share one system.
- **A group has one limit.** The limit describes the sandbox, not a version. A version that
  declares another limit for a group in use is refused when it is created; a new sandbox takes a
  new group name. A slot also honours the smallest limit any version of the workspace declared
  for its group, so versions registered before that check cannot exceed the strictest of them:
  otherwise a version with `limit: 2` takes slot 1 while one with `limit: 1` holds slot 0, and
  two executions share a sandbox that allows one.
- **No free slot is not a failure.** The handler raises `queue.Deferred`; the worker puts the
  job back with `run_after` two seconds ahead and gives the attempt back (`attempts - 1`, fenced
  like `complete` and `fail`). Waiting for a slot never exhausts a job and never shows up as a
  retry.

## Consequences

- An agent with a shared sandbox runs correctly next to other agents, at full worker
  concurrency. A run against it takes as long as its executions in sequence.
- A deferred job is claimed again after two seconds; with a long queue for one group, workers
  poll it. That is cheap (one claim, one failed try-lock) and bounded by the worker count.
- A scenario with several conversations at once (ADR-0028) is one execution and takes one slot.
- Only scenario executions take slots. Health checks and deployments do not reset state.
- The slot is not a fairness mechanism: deferred jobs of one group are not ordered among
  themselves beyond the queue's usual order.

## Alternatives considered

- **A column with a running count per agent.** Needs a decrement on every exit path and a
  sweep for crashed workers; the advisory lock gets both from the connection's lifetime.
- **One queue per agent.** A larger change to the queue and its fairness for a single knob.
- **Telling users to set the worker concurrency to 1.** What the first integration had to do;
  it slows every other agent.
