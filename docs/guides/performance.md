# Pipeline performance

What the evaluation pipeline costs on one machine. These numbers come from one run of
`scripts/perf/pipeline.py`. The console's read endpoints are measured separately by
`scripts/perf/bench.py` and `load.py` (see [scripts/perf/README.md](../../scripts/perf/README.md)).

The script starts everything itself on free ports, against a throwaway `_perf` database: the
API (2 uvicorn processes), worker processes (4 slots each), and the demo agent and its backend.
The demo agent is deterministic and answers in milliseconds, so the numbers show the platform's
own cost, not a model's. The load generator runs on the same machine, so it competes with the
servers for CPU.

**Machine:** Apple M2 (8 cores), 16 GB, macOS (Darwin 25.5), PostgreSQL 17.12 in Docker,
Python 3.12. Measured on 2026-12-04. Each number comes from a single run, so treat it as an order of magnitude, not a
benchmark.

## Results

| What | Result |
|---|---|
| Trace ingestion, no monitor | 2,000 spans/s (335 traces/s); 16 clients, 10 traces of 6 spans per request; request p50 507 ms, p95 709 ms; no errors |
| Trace ingestion, monitor checking 100% of traces | 720 spans/s (120 traces/s); request p95 2.0 s. The 2 workers checking traces compete with the API for the same CPU and database |
| Monitor throughput | 70 checks/s with 2 workers (8 slots) |
| Monitor lag (trace stored → check stored) | p50 34 s, p95 37 s, max 38 s. It took 30 s after the last trace to finish the backlog |
| Storage per ingested trace (6 spans) | traces 0.8 kB, spans 3.8 kB, online evaluations 0.5 kB. About 5 kB in total, so a million traces take about 5 GB with indexes |
| Evaluation run, 150 executions (15 scenarios × 10 repeats) | 1 worker: 6.3 s (24/s) · 2 workers: 5.3 s (29/s) · 4 workers: 4.5 s (33/s) |
| Queue wait per execution (created → started) | p95 5.4 s with 1 worker, 3.8 s with 4 |
| Release gate (`POST /releases/{id}/evaluate`) | p50 21 ms, p95 33 ms over 50 calls (one run of 15 executions) |
| A worker killed mid-run (SIGKILL, 1 of 2) | the run still completed, in 61 s instead of about 6 s. The 4 executions the killed worker held ran again once their 60 s lease expired; no result was lost or doubled |
| One workspace's backlog against another's run | workspace B's 15-execution run: 1.1 s on an idle queue, 8.1 s behind workspace A's 300 executions (7.4× slower). Fixed: with fair claims (below), 1.4 s alone and 1.1 s behind the same backlog |

## What the numbers say

- **The monitor falls behind at full sampling.** With 2 workers it checks 70 traces/s, while the
  API takes in 120 traces/s. The backlog, and so the lag, grows for as long as traffic stays
  above the check rate. Lower `sample_rate`, or add workers. Monitor jobs run behind evaluation
  runs (priority 150), so a busy evaluation queue delays them further.
- **More workers did not help much here.** Going from 4 to 16 slots made runs only 1.4× faster,
  while each execution got slower (p50 107 ms → 277 ms). That points to a shared bottleneck
  downstream of the queue. The demo agent and its backend each run as one process, and the
  backend keeps its state in memory, so it cannot be scaled out for this test. The queue's own
  ceiling was not reached and is not measured here.
- **There was no fairness between workspaces; now there is.** Jobs were claimed by priority,
  then by `run_after`, whatever their workspace, so a large run queued first delayed every
  later run in every workspace until it drained. Now, at the same priority, the workspace with
  the fewest jobs running goes next ([ADR-0002](../adr/0002-postgres-jobs.md)). After the
  change, on a fresh database: runs of 150 executions took 6.6 / 5.3 / 5.0 s with 1 / 2 / 4
  workers. That is about the same as before, within the run-to-run spread of single runs.
- **Crash recovery is bounded by the lease.** A killed worker's jobs wait out
  `job_lease_seconds` (60 s) and then run again. A shorter lease recovers sooner but needs
  heartbeats more often ([ADR-0002](../adr/0002-postgres-jobs.md)).

## Claiming from a long backlog

`claim` used to sort every runnable job on each call. With the expired-lease condition in the
same `OR`, PostgreSQL could use no index. It now claims lost jobs in a query of their own and
reads queued jobs through partial indexes. Time per claim, measured on one connection over 200
claims (p50):

| Queued jobs | Before | After |
|---|---|---|
| 1,000 in 3 workspaces | 4 ms | 8 ms (three more small queries) |
| 50,000 in 3 workspaces | 68 ms | 15 ms |
| 50,000 in 1,000 workspaces | 68 ms | 19 ms |

The fair order groups due jobs by workspace on each claim. With tens of thousands of
workspaces that each have queued jobs, this grows (124 ms for 50,000 workspaces of one job each).

## Not measured

- OTLP ingestion (`/v1/traces`): only the native `/traces/ingest` was measured.
- A real model behind the agent. Model latency would dominate execution time.
- Several machines, a managed database, or network latency between them.
- Retention sweeps over large tables. `scripts/perf/seed.py` can produce the data for that.

## Reproduce

```bash
export AGENTREL_DATABASE_URL=postgresql+psycopg://agentrel:agentrel@localhost:5433/agentrel_pipeline_perf
docker compose exec postgres createdb -U agentrel agentrel_pipeline_perf
uv run alembic upgrade head
uv run python scripts/perf/pipeline.py --json pipeline-report.json   # about 4 minutes
docker compose exec postgres dropdb -U agentrel agentrel_pipeline_perf
```

`--only ingest,runs,gate,crash,fairness` picks stages; `--help` lists the sizes (traces,
repeats, worker counts, clients). The script refuses any database whose name does not end in
`_perf`. It also does not read the keys in `.env`: it makes its own keys for the run.
