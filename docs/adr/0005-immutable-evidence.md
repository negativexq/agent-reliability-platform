# ADR-0005: Versioned, immutable evidence

**Status:** accepted · **Date:** 2026-11-28

Agent versions, dataset versions/items, scenario versions, policy versions, release
decisions, release reviews and audit events are insert-only. This is enforced twice:
the API exposes no update path, and PostgreSQL triggers raise on `UPDATE`/`DELETE`.

Evaluation runs pin the exact scenario and dataset item snapshots into executions, so a
later edit cannot change what a historical result meant. Release decisions store a
canonical JSON evidence document and its SHA-256 digest.

**Limitation:** a database superuser can disable triggers. This is application-level
append-only behavior, not tamper-proof regulatory storage (§39).
