# ADR-0002: PostgreSQL-backed durable jobs

**Status:** accepted · **Date:** 2026-11-28

## Decision
A `jobs` table claimed with `SELECT … FOR UPDATE SKIP LOCKED`, with leases
(`lease_expires_at`), heartbeats, attempt counters (used as fencing tokens), retry with
backoff, dedupe keys and cancellation. Jobs whose lease expired are reclaimable until they have
used `max_attempts`; after that the worker marks them failed and runs their exhaustion handler
(a worker that is killed never reports the failure itself, so the limit is enforced on reclaim).

## Why
- Job creation commits atomically with the business row (no dual-write problem).
- No extra infrastructure (Redis/RabbitMQ/Kafka) for a local-first, on-prem product.
- Throughput target (hundreds–thousands of executions per run) is well within Postgres.

## Rules
- Never hold a DB transaction across an agent/HTTP call.
- Handlers are idempotent: results are keyed `(execution_id, assertion_index)`; execution
  completion is fenced on `attempt`.
- A handler whose external side effect can outlast its lease records the outcome only while
  it still holds the job (`queue.holds`, which locks the job row until the write commits). A
  worker whose lease expired drops its result; the attempt that took over records its own.
  Deployments do this for every outcome; alert deliveries for failures only, since an alert
  that went out was sent whichever attempt sent it.
- At-least-once delivery is assumed; exactly-once *effects* come from idempotent persistence.

## Rejected
Celery/RQ (broker dependency), Temporal (powerful but heavy for v1), LISTEN/NOTIFY only
(not durable). LISTEN/NOTIFY may be added later to reduce polling latency.
