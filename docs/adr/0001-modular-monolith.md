# ADR-0001: Modular monolith with separate API and worker processes

**Status:** accepted · **Date:** 2026-11-28

## Context
The platform has ~20 logical components but one team, one database and strong
consistency needs (evidence, release decisions must reference exact rows).

## Decision
One Python codebase with module boundaries (`modules/<name>/{models,schemas,service,router}`),
deployed as two process types: the FastAPI API and the background worker.

## Alternatives rejected
- **Microservices:** distributed transactions for evidence, network failure modes, ops cost
  with no scaling need yet.
- **Single process with in-process background tasks:** long evaluations would die with
  API restarts and compete with request latency.

## Consequences
Modules must not import each other's internals arbitrarily; cross-module calls go through
service functions. A module can be extracted later once its load profile justifies it.
