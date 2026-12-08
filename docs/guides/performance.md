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

## The tool gateway

What a signed receipt costs a tool call: `scripts/perf/gateway.py` times signing, the spool
append and the intent journal one by one, then whole calls through `ToolGateway.call` against a
stub upstream, at 1, 16 and 64 concurrent calls. It runs in process (no HTTP, no platform) and
takes about 2 minutes. Measured on 2026-12-08, same machine as above: on macOS (APFS, the
internal SSD) and on Linux in Docker Desktop (ext4 on the VM's disk). Docker's virtual disk is
not a production disk, so take the Linux numbers as an order of magnitude. Single runs.

The steps alone, per call (ms):

| Step | Linux p50 / p95 / p99 | macOS p50 / p95 / p99 | macOS, F_FULLFSYNC |
|---|---|---|---|
| Sign (validate, canonical JSON, Ed25519) | 0.045 / 0.056 / 0.064 | 0.046 / 0.059 / 0.067 | same |
| of which Ed25519 | 0.025 / 0.029 / 0.035 | 0.026 / 0.033 / 0.039 | same |
| Spool append (write + fsync) | 0.39 / 0.60 / 0.81 | 0.056 / 0.080 / 0.11 | 3.0 / 3.9 / 4.1 |
| Intent open (write + fsync + rename + dir fsync) | 0.81 / 1.18 / 1.32 | 0.18 / 0.23 / 0.25 | 7.0 / 8.9 / 9.9 |
| Intent done (unlink + dir fsync) | 0.38 / 0.56 / 0.69 | 0.059 / 0.071 / 0.081 | 4.0 / 4.9 / 5.0 |

Whole calls (ms, calls/s). *Allowed* goes upstream, so it writes an intent; *refused* is
signed and spooled only:

| Upstream | Case | Linux c=1 | Linux c=64 | macOS c=64 | macOS c=64, F_FULLFSYNC |
|---|---|---|---|---|---|
| instant | allowed | p50 2.0, p99 2.9 · 486/s | p50 2.0, p99 2.7 · 505/s | p50 0.50, p99 0.69 · 1,924/s | p50 15, p99 25 · 63/s |
| instant | allowed, fsync off | p50 0.24, p99 0.36 · 4,114/s | p50 0.24, p99 0.35 · 4,057/s | p50 0.47, p99 0.63 · 2,099/s | |
| instant | refused | p50 0.48, p99 0.83 · 2,027/s | p50 0.47, p99 0.92 · 2,047/s | p50 0.14, p99 0.20 · 6,993/s | |
| 20 ms | allowed | p50 29, p99 34 · 34/s | p50 115, p99 132 · 552/s | p50 34, p99 51 · 1,795/s | p50 944, p99 996 · 68/s |
| 20 ms | allowed, fsync off | p50 25, p99 28 · 40/s | p50 22, p99 27 · 2,826/s | p50 32, p99 35 · 1,982/s | |

What the numbers say:

- **Signing is not the cost.** About 0.05 ms per receipt, half of it Ed25519 and half
  validation and canonical JSON. Turning fsync off leaves a call at 0.24 ms on Linux.
- **fsync is the cost.** An allowed call makes four (spool, intent file, intent directory twice):
  about 1.6 of its 2.0 ms on Linux. A refused call makes one, plus a directory flush with
  nothing to flush. The intent journal costs about twice the spool, since it flushes a file and
  its directory.
- **The writes block the event loop, so concurrency does not help.** They are synchronous calls
  inside async handlers. With an instant upstream, Linux stays at about 500 calls/s from c=1 to
  c=64. With a 20 ms upstream, calls that should overlap queue behind each other's flushes:
  p50 115 ms at c=64 instead of 22 ms with fsync off, and throughput stops at the same ~550/s.
  The chain's lock is never waited on (p99 under 0.01 ms): the loop is the bottleneck, not the lock.
- **On macOS `os.fsync` is not durable.** It does not flush the drive's cache; the numbers with
  plain fsync are about the same as with fsync off. A flush that survives power loss
  (`F_FULLFSYNC`) takes 3 to 7 ms per step, and the gateway then completes about 70 calls/s at
  any concurrency, with p50 944 ms at c=64 behind a 20 ms upstream. The gateway does not use
  `F_FULLFSYNC`, so on macOS its spool is not power-loss safe. Production gateways belong on Linux.
- What would help, not done: moving the writes off the loop (a thread, keeping the spool's
  order), and group commit (one fsync for the receipts of several concurrent calls). One agent
  making a few calls per second is far from the ceiling; one gateway serving many agents, or a
  slow disk, is not.

Reproduce, with the spool on the disk you will deploy on:

```bash
uv run python scripts/perf/gateway.py --dir /path/on/that/disk --json gateway-report.json
uv run python scripts/perf/gateway.py --upstream-ms 20 --calls 1500
```

## Not measured

- OTLP ingestion (`/v1/traces`): only the native `/traces/ingest` was measured.
- The gateway over HTTP or MCP, with the platform receiving its spool, on a production disk.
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
