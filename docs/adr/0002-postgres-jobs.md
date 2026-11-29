# ADR-0002: PostgreSQL-backed durable jobs

**Status:** accepted · **Date:** 2026-11-28

## Decision
A `jobs` table claimed with `SELECT … FOR UPDATE SKIP LOCKED`, with leases
(`lease_expires_at`), heartbeats, attempt counters (used as fencing tokens), retry with
backoff, dedupe keys and cancellation. Jobs whose lease expired are reclaimable.

## Why
- Job creation commits atomically with the business row (no dual-write problem).
- No extra infrastructure (Redis/RabbitMQ/Kafka) for a local-first, on-prem product.
- Throughput target (hundreds–thousands of executions per run) is well within Postgres.

## Rules
- Never hold a DB transaction across an agent/HTTP call.
- Handlers are idempotent: results are keyed `(execution_id, assertion_index)`; execution
  completion is fenced on `attempt`.
- At-least-once delivery is assumed; exactly-once *effects* come from idempotent persistence.

## Rejected
Celery/RQ (broker dependency), Temporal (powerful but heavy for v1), LISTEN/NOTIFY only
(not durable). LISTEN/NOTIFY may be added later to reduce polling latency.
