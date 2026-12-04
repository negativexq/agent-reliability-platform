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
| One workspace's backlog against another's run | workspace B's 15-execution run: 1.1 s on an idle queue, 8.1 s behind workspace A's 300 executions (7.4× slower) |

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
- **There is no fairness between workspaces.** Jobs are claimed by priority, then by
  `run_after`, whatever their workspace. A large run queued first delays every later run in
  every workspace until it drains. [known-limitations.md](../known-limitations.md) records this.
- **Crash recovery is bounded by the lease.** A killed worker's jobs wait out
  `job_lease_seconds` (60 s) and then run again. A shorter lease recovers sooner but needs
  heartbeats more often ([ADR-0002](../adr/0002-postgres-jobs.md)).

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
