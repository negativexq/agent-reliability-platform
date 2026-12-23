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
| Sign (validate, canonical JSON, Ed25519) | 0.045 / 0.057 / 0.066 | 0.046 / 0.059 / 0.066 | same |
| of which Ed25519 | 0.025 / 0.029 / 0.035 | 0.026 / 0.032 / 0.038 | same |
| Verify the user's token, ES256 / RS256 / EdDSA (p50, 2026-12-23) | | 0.10 / 0.08 / 0.13 | same |
| Spool append (write + fsync) | 0.38 / 0.57 / 0.65 | 0.049 / 0.069 / 0.090 | 3.0 / 4.0 / 4.1 |
| Intent open (write + fsync + rename + dir fsync) | 0.78 / 1.17 / 1.41 | 0.17 / 0.23 / 0.25 | 7.0 / 9.0 / 9.2 |
| Intent done (unlink) | 0.009 / 0.011 / 0.014 | 0.044 / 0.057 / 0.071 | 0.058 / 0.14 / 0.20 |

**The first measurement found the disk writes blocking the event loop**: every fsync ran
synchronously inside the async handlers, four per allowed call, so concurrent calls queued
behind each other's flushes. Now the spool's flushes are grouped (one fsync, in a thread,
covers every receipt written before it started), the intent is written in a thread, and
removing an intent is no longer flushed per call (compaction flushes the intent directory
first, with every removal). Before and after, an allowed call (p50 / p99 ms, calls/s):

| Where | Upstream | Concurrency | Before | After | fsync off (after) |
|---|---|---|---|---|---|
| Linux | instant | 1 | 2.0 / 2.9 · 486/s | 1.6 / 2.4 · 615/s | 0.40 / 0.58 · 2,389/s |
| Linux | instant | 64 | · 505/s | · 2,200/s | · 2,616/s |
| Linux | 20 ms | 16 | 30 / 40 · 535/s | 26 / 31 · 605/s | 24 / 30 · 656/s |
| Linux | 20 ms | 64 | 115 / 132 · 552/s | 33 / 53 · 1,863/s | 28 / 43 · 2,231/s |
| macOS, F_FULLFSYNC | instant | 64 | · 63/s | · 208/s | |
| macOS, F_FULLFSYNC | 20 ms | 16 | 233 / 254 · 69/s | 83 / 107 · 195/s | |
| macOS, F_FULLFSYNC | 20 ms | 64 | 944 / 996 · 68/s | 312 / 453 · 208/s | |

With an instant upstream and more than one call at a time, compare calls/s, not latency: before,
the calls did not overlap at all (nothing yielded), so each one's wait for the others fell
outside the time measured; now they overlap and the latency includes it. A refused call (signed
and spooled, never sent) went from 0.48 to 0.51 ms at c=1 on Linux, the cost of the thread hop,
and from 2,047 to 9,787 calls/s at c=64.

What the numbers say:

- **Signing is not the cost.** About 0.05 ms per receipt, half of it Ed25519 and half
  validation and canonical JSON. A call with fsync off takes 0.4 ms on Linux.
- **fsync was the cost, and grouping it removes most of it under load.** At 64 concurrent calls
  one spool flush covers about 30 receipts (0.037 flushes per call with an instant upstream), and
  an allowed call with fsync is within about 20% of one without.
- **The intent is now the larger share.** It is flushed per call (file and directory) before the
  call goes upstream, in a thread, so calls overlap but each still waits for its own. On a disk
  where a flush is slow (macOS with `F_FULLFSYNC`: 3 to 7 ms) this bounds the gateway at about
  200 calls/s. Grouping intents too (one journal file, flushed for several calls) would lift it;
  not done.
- **On macOS `os.fsync` is not durable.** It does not flush the drive's cache; the numbers with
  plain fsync are about the same as with fsync off. The gateway does not use `F_FULLFSYNC`, so on
  macOS its spool is not power-loss safe. Production gateways belong on Linux.
- The chain's lock is never waited on (p99 under 0.01 ms).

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
