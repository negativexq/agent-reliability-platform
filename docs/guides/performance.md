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
Python 3.12. Measured on 2026-12-04, trace ingestion and the monitor again on 2026-12-24. Each number comes from a single run, so treat it as an order of magnitude, not a
benchmark.

## Results

| What | Result |
|---|---|
| Trace ingestion, no monitor | 1,700 spans/s (283 traces/s); 16 clients, 10 traces of 6 spans per request; request p50 663 ms, p95 799 ms; no errors |
| Trace ingestion, monitor checking 100% of traces | 1,500 spans/s (251 traces/s); request p95 1.0 s. The 2 workers checking traces compete with the API for the same CPU and database |
| Monitor throughput | 181 checks/s with 2 workers (8 slots), while traces arrive as fast as the API takes them. 74–77 in three runs before [the change below](#the-monitor-with-many-stored-results) |
| Monitor lag (trace stored → check stored) | p50 8.3 s, p95 9.9 s, max 11.8 s in that burst (p50 28–32 s before); under a second while the workers keep up. It took 8 s after the last trace to finish the backlog |
| Storage per ingested trace (6 spans) | traces 0.9 kB, spans 4.0 kB, online evaluations 0.6 kB. About 5 kB in total, so a million traces take about 5 GB with indexes |
| Evaluation run, 150 executions (15 scenarios × 10 repeats) | 1 worker: 6.3 s (24/s) · 2 workers: 5.3 s (29/s) · 4 workers: 4.5 s (33/s) |
| Queue wait per execution (created → started) | p95 5.4 s with 1 worker, 3.8 s with 4 |
| Release gate (`POST /releases/{id}/evaluate`) | p50 21 ms, p95 33 ms over 50 calls (one run of 15 executions) |
| A worker killed mid-run (SIGKILL, 1 of 2) | the run still completed, in 61 s instead of about 6 s. The 4 executions the killed worker held ran again once their 60 s lease expired; no result was lost or doubled |
| One workspace's backlog against another's run | workspace B's 15-execution run: 1.1 s on an idle queue, 8.1 s behind workspace A's 300 executions (7.4× slower). Fixed: with fair claims (below), 1.4 s alone and 1.1 s behind the same backlog |

## What the numbers say

- **The monitor keeps up with 180 traces/s at full sampling** on this machine, with 2 workers. Above
  its check rate the backlog, and so the lag, grows for as long as the traffic lasts; then lower
  `sample_rate`. More workers help only while the database has room: 4 of them kept up with 240
  traces/s and not with 300. Monitor jobs run behind evaluation runs (priority 150), so a busy
  evaluation queue delays them further.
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

## The monitor with many stored results

**Why.** The first version of this page said the monitor falls behind at 70 checks/s and advised more
workers. Measured again at a constant rate, that advice was wrong: 2 and 4 workers both stopped at
80–90 checks/s, with the database busy. After every check the monitor compared failure rates, and
for that it read and sorted every result it had ever stored. Results were never
deleted, so each check made the next one slower.

**How it was measured.** Traces of 6 spans arrive at a constant rate for 20 s whatever the platform
does (an open loop: a load generator that waits for answers slows down with the server and hides the
backlog), the monitor checks all of them, 2 workers with 4 slots, and it starts with 200,000 stored
results. Same machine as above, everything on it.

| Traces/s | Before: checks/s | Before: backlog after 20 s | After: checks/s | After: backlog |
|---|---|---|---|---|
| 20 | 16 | 71, growing | 20 | at most 10 |
| 60 | 14 | 903, growing | 60 | at most 30 |
| 120 | – | – | 117–119 | at most 73 |
| 180 | – | – | 173–176 | at most 120 |
| 240 | – | – | 222 | 316, growing |

Before, 592 of the 1,600 checks were also lost: PostgreSQL sorts such a table in parallel, parallel
workers share `/dev/shm`, Docker gives it 64 MB, and the query failed with `could not resize shared
memory segment` on all three attempts of the job. After, none of 18,400 failed, and at 60 traces/s the
database used 0.3 cores instead of 5.4.

**What changed.**

- The comparison is a job of its own, once per 10 s and agent version (`AGENTREL_ONLINE_EVAL_COMPARE_S`),
  not part of every check. Prometheus does the same: rules are evaluated
  [at a regular interval](https://prometheus.io/docs/prometheus/3.5/configuration/recording_rules/), not per
  sample. A comparison that fails is tried again and takes no check with it.
- It reads the newest 250 results through an index in exactly the order it asks for. PostgreSQL can then
  [fetch the first rows directly](https://www.postgresql.org/docs/current/indexes-ordering.html); otherwise it
  has to sort all of them to know which are first. The index takes 34 MB for 260,000 results.
- Compose gives PostgreSQL 1 GB of shared memory, as the
  [image's own documentation](https://github.com/docker-library/docs/blob/master/postgres/content.md) advises.
  This is a ceiling and not memory set aside. It keeps a parallel query from failing and makes none faster.

**An order that fits is not enough.** The first fix tried only changed the query so that an existing index
had its order. With current statistics it took 0.6 ms instead of 180. But a version that has just been
deployed is newer than the statistics, and for it the same query took 152 ms, as before: PostgreSQL
expected no rows and sorted what it found. With the index that names the version it takes 0.5 ms either way.
`tests/integration/test_failure_rate_comparison.py` therefore checks the plan and not the time: with statistics
that know a version and with statistics that have never seen it, no plan may sort or read many more
results than it returns.

**With a million.** The same load on 1,000,000 stored traces of 6 spans with their results, spread over 90
days (4.7 GB with indexes, statistics current), 2 workers:

| Traces/s | Checks/s | Backlog in 20 s | Lag p95 |
|---|---|---|---|
| 60 | 59 | at most 30 | 0.6 s |
| 120 | 119 | at most 90 | 0.7 s |
| 180 | 176 | at most 238, 70 at the end | 1.2 s |
| 240 | 176 | 1,050, growing | 5.3 s |

None of the 12,000 checks failed. The code from before the change, on the same data and with 1 GB of shared
memory, checked 16 of 400 traces in 80 s. It lost none, so the memory ended the failures and the index
and the job of its own ended the slowness.

**The console's pages with a million.** The checks kept their speed, the pages did not. Migration 0052 and
three queries changed that (p50 of 5 requests, nothing else running; the data after has 10,000 traces
checked twice as well):

| Page | Before | After |
|---|---|---|
| A monitor's newest results | 1,332 ms | 9 ms |
| The same, only failed ones | 124 ms | 9 ms |
| List of monitors | 625 ms | 52 ms |
| A monitor | 592 ms | 54 ms |
| Its trend, 24 hours | 116 ms | 19 ms |
| Its trend, 30 days (330,000 results) | 535 ms | 284 ms |
| List of traces | 172 ms | 56 ms |

- **A list needs an index in its own order**, with the id that breaks ties. Without one PostgreSQL reads the
  table to find the newest 50. Results that did not pass are few, so they get a small index of their own
  (3 MB): else a filter that matches almost nothing walks through everything that passed.
- **Only a recheck can replace a result.** Each query asked, for every result, whether a newer revision
  exists, and looked for it among all results. `revision > 1` says the same and leaves the few rechecks.
- **The trend counts first and joins after**, so it sorts 60 rows and not 340,000.

The same requests to the code before and after, on one database, gave the same answers. The indexes take 116 MB
per million traces, and 180 traces/s were still checked as they came. What is left grows with what a page
shows: the trend reads the results in its window, and the totals count an index. A table of daily sums would
end that too, and is not worth its upkeep at this size.

**Left.** In the first minute of a new, empty database under heavy load, PostgreSQL keeps the plans it made
for empty tables until it has analyzed them for the first time, and looks a trace up among all of the
workspace. 4 workers then checked 188 traces/s of 240 and the database used twice the CPU. It passes by
itself.

### Deleting old results

Results can have a [period](production-monitoring.md#how-long-results-are-kept) since 2026-12-24. The question is what the sweep does to
checks that go on. One monitor, ten agent versions, a million results over a year, a period of 90 days, and a result stored every
10 ms all the while (`scripts/perf/check_retention.py`):

| | |
|---|---|
| Deleted | 751,927 in 6.4 s, 5,000 per transaction |
| Storing one result, median (p95) | 3.1 ms (4.5) before, 5.6 ms (12.9) during |
| The next sweep, with nothing to delete | 48 ms |

It is one laptop and a database with nothing else to do. The file on disk does not get smaller; PostgreSQL uses the room for
new results.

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

### Reading the facts again before a change

`scripts/perf/fact_refresh.py`, about a minute, 2026-12-25: gateway and demo backend as processes on one
Mac, a refund over HTTP.

| Median (p95) of a refund | with what the session has | order and policy read again |
|---|---|---|
| the backend answers at once | 3.8 ms (4.1) | 7.5 ms (8.2) |
| the backend needs 20 ms | 29.2 ms (30.1) | 58.1 ms (60.2) |

Both are read at the same time. What it buys is in
[ADR-0049](../adr/0049-facts-read-again-before-a-change.md#measured).

The measurement also found lost time in every call to an upstream: the gateway read the list of trusted
certificates from disk each time. Read once, the refund in the first row went from 11.5 to 3.8 ms. The next
table is from before that.

### Sharing sessions, and large answers

Measured on 2026-12-24 over HTTP: three gateway processes and the demo backend on one Mac with 8 cores, PostgreSQL 17 in Docker.

| A call that only reads | one at a time, median (p95) | 16 at a time, median (p95) |
|---|---|---|
| each gateway for itself | 6.4 ms (8.6) | 42 ms (77) |
| a shared folder | 6.5 ms (9.3) | 43 ms (84) |
| PostgreSQL (`shared_db`) | 8.2 ms (11.2) | 50 ms (95) |

A change whose record is looked up costs more since the copies tell each other of their changes: 0.9 ms with a folder and 3 ms with PostgreSQL
([ADR-0068](../adr/0068-copies-know-each-others-changes.md#tried), 2026-12-30, without HTTP).

What it buys is in [ADR-0046](../adr/0046-sessions-in-postgresql.md#measured). The numbers are in
`scripts/perf/results/shared-sessions.json`.

A tool that answered with 300 MB made a gateway's memory grow from 92 to 104 MB, and the call ended after 0.04 s
(`max_response_bytes`, 5 MB). With the limit out of the way it grew to 1,236 MB. One try each.

### Many calls at once

One gateway process over HTTP on one Mac with 8 cores, 2026-12-31. A tool that hangs, and another one beside it:

| | Without a limit | With `max_calls` (200 a tool server) |
|---|---|---|
| 1,000 calls to the tool that hangs: the other tool, p50 (p95) | 29 ms (93) | 2.9 ms (4.5) |
| memory, open files | 172 MB, 2,028 | 137 MB, 229 |

1,600 calls to a fast tool in the same moment, single runs: without a limit all were answered, p95 6.0 s. With 500, 908 were answered (p95 4.8 s) and 692 refused (p50 0.7 s, p95 1.8 s).
With 200, 1,029 were answered (p95 4.8 s) and 571 refused. So a limit bounds the wait and does not make a process faster. Reasons:
[ADR-0072](../adr/0072-a-gateway-that-runs-for-long.md).

## One busy key beside a person

40 clients that read with one key without a pause made another person's pages take 510 ms (p50) instead of 15 ms. With four requests at
once per caller they take 41 ms, and the busy key is as fast as before. Table and reasons:
[ADR-0048](../adr/0048-one-caller-cannot-take-the-api.md). Script: `scripts/perf/fair_use.py`.

## Not measured

- OTLP ingestion (`/v1/traces`): only the native `/traces/ingest` was measured.
- The gateway over HTTP or MCP, with the platform receiving its spool, on a production disk.
- A real model behind the agent. Model latency would dominate execution time.
- Several machines, a managed database, or network latency between them.
- Retention sweeps over many traces ([check results](#deleting-old-results) were measured). `scripts/perf/seed.py` can produce the data for that.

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
