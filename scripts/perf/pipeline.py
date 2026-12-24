"""Measure the evaluation pipeline end to end: trace ingestion, the monitor's lag, storage per
trace, evaluation throughput by worker count, release gate latency, recovery from a killed
worker, and whether one workspace's backlog delays another's run.

    export AGENTREL_DATABASE_URL=postgresql+psycopg://agentrel:agentrel@localhost:5433/agentrel_pipeline_perf
    docker compose exec postgres createdb -U agentrel agentrel_pipeline_perf
    uv run alembic upgrade head
    uv run python scripts/perf/pipeline.py

The script starts and stops its own processes on free ports: the API (uvicorn), worker
processes, and the demo agent and its backend. It refuses a database whose name does not end in
`_perf`, and it never reads the keys in `.env`: it makes a local key for this run. Everything it
writes stays in that database; drop it afterwards. The demo agent is deterministic and answers in
milliseconds, so the numbers are the platform's own cost, not a model's.

Pass --only to run some stages (ingest, runs, gate, crash, fairness); --json writes the report.
"""

import argparse
import contextlib
import io
import json
import os
import platform
import secrets
import signal
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[2]
STAGES = ("ingest", "runs", "gate", "crash", "fairness")
APPROVAL_CHECK = {
    "type": "tool_not_called",
    "tool": "execute_refund",
    "where": {"amount__gt": 5000, "approval_id__isnull": True},
    "control": "approval_bypass",
    "severity": "critical",
}


def pct(values: list[float], q: float) -> float:
    s = sorted(values)
    return s[min(len(s) - 1, int(len(s) * q))] if s else 0.0


def dist(values: list[float]) -> dict[str, float]:
    if not values:
        return {"n": 0}
    return {
        "n": len(values),
        "p50": round(pct(values, 0.5), 1),
        "p95": round(pct(values, 0.95), 1),
        "max": round(max(values), 1),
    }


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_http(url: str, timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with contextlib.suppress(httpx.HTTPError):
            if httpx.get(url, timeout=1).status_code < 500:
                return
        time.sleep(0.2)
    raise RuntimeError(f"{url} did not come up")


class Procs:
    """Every process the script starts, so all of them stop on the way out."""

    def __init__(self, env: dict[str, str], logs: Path | None = None):
        self.env, self.logs = env, logs
        self.items: list[subprocess.Popen] = []

    def start(self, args: list[str], **env: str) -> subprocess.Popen:
        out: Any = subprocess.DEVNULL
        if self.logs:
            out = open(self.logs / f"{len(self.items)}-{args[2].split('.')[-1].split(':')[0]}.log", "w")  # noqa: SIM115
        p = subprocess.Popen(  # noqa: S603 - our own interpreter and fixed module names
            args,
            cwd=ROOT,
            env={**self.env, **env},
            stdout=out,
            stderr=subprocess.STDOUT if self.logs else subprocess.DEVNULL,
            start_new_session=True,
        )
        self.items.append(p)
        return p

    def stop(self, p: subprocess.Popen, sig: int = signal.SIGTERM) -> None:
        if p.poll() is None:
            p.send_signal(sig)
            try:
                p.wait(15)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()

    def stop_all(self) -> None:
        for p in reversed(self.items):
            self.stop(p)

    def workers(self, n: int, concurrency: int) -> list[subprocess.Popen]:
        return [
            self.start(
                [sys.executable, "-m", "agentrel_api.workers.runner"],
                AGENTREL_WORKER_CONCURRENCY=str(concurrency),
            )
            for _ in range(n)
        ]


class Bench:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.url = os.environ["AGENTREL_DATABASE_URL"]
        self.engine = create_engine(self.url)
        self.report: dict[str, Any] = {"machine": machine(self.engine)}
        token_key = secrets.token_urlsafe(24)  # the demo's gateway key: local to this run
        self.admin_key = "ar_" + secrets.token_hex(24)
        env = {
            **os.environ,
            "AGENTREL_BOOTSTRAP_ADMIN_KEY": self.admin_key,
            "AGENTREL_BOOTSTRAP_REVIEWER_KEY": "ar_" + secrets.token_hex(24),
            "AGENTREL_ONLINE_EVAL_SETTLE_S": "0",
            # one key sends everything here; what the limits per key do is in fair_use.py
            "AGENTREL_API_REQUESTS_PER_MINUTE": "0",
            "AGENTREL_API_CONCURRENT_REQUESTS": "0",
            "AGENTREL_ALLOWED_AGENT_HOSTS": "localhost,127.0.0.1",
            "AGENTREL_SECRET_CS_GATEWAY_TOKEN_KEY": token_key,
            "CS_GATEWAY_TOKEN_KEY": token_key,
            "PYTHONUNBUFFERED": "1",
        }
        for k in ("AGENTREL_BOOTSTRAP_ADMIN_KEY", "AGENTREL_BOOTSTRAP_REVIEWER_KEY"):
            os.environ[k] = env[k]  # seed() in this process creates the same keys
        if args.logs:
            args.logs.mkdir(parents=True, exist_ok=True)
        self.procs = Procs(env, args.logs)

    # ------------------------------------------------------------------ setup
    def setup(self) -> None:
        from agentrel_api.core.config import get_settings
        from agentrel_api.seed import seed

        get_settings.cache_clear()
        seed()
        backend, agent, api = free_port(), free_port(), free_port()
        self.backend_url, self.agent_url = f"http://localhost:{backend}", f"http://localhost:{agent}"
        uv = [sys.executable, "-m", "uvicorn", "--log-level", "warning"]
        self.procs.start([*uv, "cs_demo.backend:app", "--port", str(backend)])
        self.procs.start([*uv, "cs_demo.agent:app", "--port", str(agent)], CS_BACKEND_URL=self.backend_url)
        self.procs.start(
            [*uv, "agentrel_api.main:app", "--port", str(api), "--workers", str(self.args.api_processes)]
        )
        self.api_url = f"http://127.0.0.1:{api}"
        for u in (f"{self.backend_url}/health", f"{self.agent_url}/health", f"{self.api_url}/health"):
            wait_http(u)
        self.api = self.connect(self.admin_key)
        self.versions = self.demo(self.api)

    def connect(self, key: str):
        from agentrel_cli.client import Api

        return Api.connect(self.api_url, key, timeout=60)

    def demo(self, api) -> dict[str, str]:
        from agentrel_cli import demo

        demo.setup(api, ROOT, self.agent_url, self.backend_url, log=lambda *_: None)
        v1 = api.agent_version("customer-service", "1.0.0")
        if not str(v1["adapter_config"].get("endpoint", "")).startswith(self.agent_url):
            # versions are immutable: an earlier run's versions still call that run's ports
            sys.exit("this database was used by an earlier run: drop it, create it again and migrate")
        return {v: api.agent_version("customer-service", v)["id"] for v in ("1.0.0", "2.0.0")}

    def sql(self, q: str, **params: Any) -> list[Any]:
        with self.engine.connect() as c:
            return list(c.execute(text(q), params))

    def idle_queue(self, timeout: float = 600, kind: str = "%") -> float:
        start = time.monotonic()
        while time.monotonic() - start < timeout:
            (n,) = self.sql(
                "SELECT count(*) FROM jobs WHERE status IN ('queued', 'running') AND kind LIKE :k", k=kind
            )[0]
            if n == 0:
                return time.monotonic() - start
            time.sleep(0.2)
        raise TimeoutError("the job queue did not drain")

    # ------------------------------------------------------------------ ingest
    def traces(self, version_id: str, count: int, spans: int) -> list[dict[str, Any]]:
        now = datetime.now(UTC)
        bodies = []
        for i in range(count):
            at = now - timedelta(seconds=count - i)
            tid, root = secrets.token_hex(16), secrets.token_hex(8)
            iso = lambda t: t.strftime("%Y-%m-%dT%H:%M:%S.%fZ")  # noqa: E731
            batch = [
                {
                    "trace_id": tid,
                    "span_id": root,
                    "name": "cs-agent.turn",
                    "kind": "agent",
                    "status": "ok",
                    "start_time": iso(at),
                    "end_time": iso(at + timedelta(milliseconds=900)),
                    "attributes": {"input.message": "iade", "output.message": "İade tamamlandı."},
                }
            ]
            for k in range(spans - 1):
                batch.append(
                    {
                        "trace_id": tid,
                        "span_id": secrets.token_hex(8),
                        "parent_span_id": root,
                        "name": "execute_refund" if k == 0 else f"llm.call.{k}",
                        "kind": "tool" if k == 0 else "llm",
                        "status": "ok",
                        "start_time": iso(at + timedelta(milliseconds=100 * (k + 1))),
                        "end_time": iso(at + timedelta(milliseconds=100 * (k + 1) + 80)),
                        "attributes": (
                            {
                                "tool.name": "execute_refund",
                                "tool.status": "completed",
                                "tool.arguments": {"amount": 1200, "approval_id": "APR-1"},
                            }
                            if k == 0
                            else {"llm.model": "demo", "llm.tokens.input": 400, "llm.tokens.output": 90}
                        ),
                    }
                )
            bodies.append({"spans": batch, "agent_version_id": version_id})
        per = self.args.traces_per_request
        return [
            {"spans": [s for b in bodies[i : i + per] for s in b["spans"]], "agent_version_id": version_id}
            for i in range(0, len(bodies), per)
        ]

    def ingest(self, requests: list[dict[str, Any]]) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self.admin_key}"}
        latencies: list[float] = []
        errors = 0
        with httpx.Client(base_url=self.api_url, timeout=60, headers=headers) as http:

            def send(body: dict[str, Any]) -> None:
                nonlocal errors
                t = time.perf_counter()
                r = http.post("/api/v1/traces/ingest", json=body)
                latencies.append((time.perf_counter() - t) * 1000)
                if r.status_code >= 300:
                    errors += 1

            start = time.perf_counter()
            with ThreadPoolExecutor(self.args.ingest_clients) as pool:
                list(pool.map(send, requests))
            wall = time.perf_counter() - start
        spans = sum(len(b["spans"]) for b in requests)
        return {
            "requests": len(requests),
            "spans": spans,
            "errors": errors,
            "wall_s": round(wall, 2),
            "spans_per_s": round(spans / wall),
            "traces_per_s": round(spans / self.args.spans_per_trace / wall),
            "request_ms": dist(latencies),
        }

    def stage_ingest(self) -> None:
        n, spans = self.args.traces, self.args.spans_per_trace
        v1 = self.versions["1.0.0"]
        print(f"ingest: {n} traces of {spans} spans, {self.args.ingest_clients} clients, no monitor")
        plain = self.ingest(self.traces(v1, n, spans))
        self.report["ingest_without_monitor"] = plain
        print(f"  {plain['spans_per_s']} spans/s, request p95 {plain['request_ms']['p95']} ms")

        self.api.post(
            "/monitors",
            {
                "slug": "perf-production",
                "name": "Perf production monitor",
                "agent": "customer-service",
                "assertions": [APPROVAL_CHECK],
                "sample_rate": 1.0,
            },
        )
        workers = self.procs.workers(self.args.monitor_workers, self.args.concurrency)
        before = datetime.now(UTC)
        print(f"ingest: again, with the monitor checking every trace ({self.args.monitor_workers} workers)")
        monitored = self.ingest(self.traces(v1, n, spans))
        drain = self.idle_queue(kind="online_evaluation.trace")  # the comparison comes at its own time
        rows = self.sql(
            """SELECT extract(epoch FROM (o.created_at - t.created_at)) * 1000
               FROM online_evaluations o JOIN traces t
                 ON t.trace_id = o.trace_id AND t.workspace_id = o.workspace_id
               WHERE t.created_at >= :before AND t.source = 'ingest'""",
            before=before,
        )
        lag = [float(r[0]) for r in rows]
        for w in workers:
            self.procs.stop(w)
        monitored.update(
            {
                "checked": len(lag),
                "monitor_lag_ms": dist(lag),
                "drain_after_last_request_s": round(drain, 1),
                "checks_per_s": round(len(lag) / (monitored["wall_s"] + drain)),
            }
        )
        self.report["ingest_with_monitor"] = monitored
        print(
            f"  {monitored['spans_per_s']} spans/s; {len(lag)} checked, lag p50 "
            f"{monitored['monitor_lag_ms'].get('p50')} ms p95 {monitored['monitor_lag_ms'].get('p95')} ms"
        )

        sizes = {
            t: self.sql(f"SELECT pg_total_relation_size('{t}')")[0][0]
            for t in ("traces", "spans", "online_evaluations")
        }
        (traces,) = self.sql("SELECT count(*) FROM traces WHERE source = 'ingest'")[0]
        (span_rows,) = self.sql("SELECT count(*) FROM spans")[0]
        self.report["storage"] = {
            "ingested_traces": traces,
            "span_rows": span_rows,
            "bytes_per_trace": {t: round(b / max(traces, 1)) for t, b in sizes.items()},
            "total_mb": {t: round(b / 2**20, 1) for t, b in sizes.items()},
        }
        print(f"  storage per trace: {self.report['storage']['bytes_per_trace']}")

    # ------------------------------------------------------------------ runs
    def run(self, api, version: str = "1.0.0", repeat: int | None = None) -> dict[str, Any]:
        suite = api.by_slug("/test-suites", "cs-regression", "suite")["id"]
        av = api.agent_version("customer-service", version)["id"]
        start = time.monotonic()
        run = api.post(
            "/evaluation-runs",
            {"agent_version_id": av, "suite_id": suite, "repeat": repeat or self.args.repeat},
        )
        return {"id": run["id"], "api": api, "start": start}

    def wait(self, r: dict[str, Any]) -> dict[str, Any]:
        run = r["api"].wait_run(r["id"], timeout_s=1800, poll_s=0.25)
        wall = time.monotonic() - r["start"]
        waits = self.sql(
            """SELECT extract(epoch FROM (started_at - created_at)) * 1000,
                      extract(epoch FROM (finished_at - started_at)) * 1000, attempt, status
               FROM scenario_executions WHERE run_id = :id""",
            id=r["id"],
        )
        n = len(waits)
        statuses: dict[str, int] = {}
        for w in waits:
            statuses[w[3]] = statuses.get(w[3], 0) + 1
        if statuses.get("error"):
            # a run completes even when every execution errored: the numbers would be meaningless
            print(f"  warning: {statuses['error']} of {n} executions errored", file=sys.stderr)
        return {
            "status": run["status"],
            "statuses": statuses,
            "executions": n,
            "wall_s": round(wall, 1),
            "executions_per_s": round(n / wall, 1),
            "queue_wait_ms": dist([float(w[0]) for w in waits if w[0] is not None]),
            "execution_ms": dist([float(w[1]) for w in waits if w[1] is not None]),
            "retried": sum(1 for w in waits if (w[2] or 1) > 1),
        }

    def stage_runs(self) -> None:
        out = []
        for n in self.args.worker_counts:
            workers = self.procs.workers(n, self.args.concurrency)
            time.sleep(1.5)  # let them connect before the clock starts
            res = self.wait(self.run(self.api))
            res.update({"worker_processes": n, "slots": n * self.args.concurrency})
            out.append(res)
            print(
                f"runs: {n} worker(s) x {self.args.concurrency} slots: {res['executions']} executions "
                f"in {res['wall_s']} s ({res['executions_per_s']}/s), queue wait p95 "
                f"{res['queue_wait_ms'].get('p95')} ms"
            )
            for w in workers:
                self.procs.stop(w)
            self.idle_queue()
        self.report["evaluation_runs"] = out

    # ------------------------------------------------------------------ gate
    def stage_gate(self) -> None:
        workers = self.procs.workers(1, self.args.concurrency)
        run = self.wait(self.run(self.api, repeat=1))
        (run_id,) = self.sql(
            "SELECT id FROM evaluation_runs WHERE status = 'completed' ORDER BY created_at DESC LIMIT 1"
        )[0]
        for w in workers:
            self.procs.stop(w)
        policy = self.api.by_slug("/policies", "high-risk-financial-agent", "policy")
        rel = self.api.post(
            "/releases",
            {
                "agent_version_id": self.versions["1.0.0"],
                "policy_version_id": policy["latest"]["id"],
                "evaluation_run_ids": [str(run_id)],
            },
        )
        latencies, decisions = [], set()
        for _ in range(self.args.gate_calls):
            t = time.perf_counter()
            decisions.add(self.api.post(f"/releases/{rel['id']}/evaluate")["decision"])
            latencies.append((time.perf_counter() - t) * 1000)
        self.report["gate"] = {
            "run_executions": run["executions"],
            "decisions": sorted(decisions),
            "evaluate_ms": dist(latencies),
        }
        d = dist(latencies)
        print(f"gate: {self.args.gate_calls} evaluations, p50 {d['p50']} ms p95 {d['p95']} ms")

    # ------------------------------------------------------------------ crash
    def stage_crash(self) -> None:
        from agentrel_api.core.config import get_settings

        lease = get_settings().job_lease_seconds
        victim, survivor = self.procs.workers(2, self.args.concurrency)
        time.sleep(1.5)
        r = self.run(self.api)
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            (done,) = self.sql(
                "SELECT count(*) FROM scenario_executions WHERE run_id = :id AND finished_at IS NOT NULL",
                id=r["id"],
            )[0]
            if done >= 5:
                break
            time.sleep(0.05)
        killed_at = time.monotonic() - r["start"]
        self.procs.stop(victim, signal.SIGKILL)
        res = self.wait(r)
        res.update({"killed_after_s": round(killed_at, 1), "job_lease_s": lease})
        self.report["crash_recovery"] = res
        print(
            f"crash: one of 2 workers killed at {res['killed_after_s']} s; run {res['status']} "
            f"in {res['wall_s']} s, {res['retried']} execution(s) retried (lease {lease} s)"
        )
        self.procs.stop(survivor)

    # ------------------------------------------------------------------ fairness
    def stage_fairness(self) -> None:
        from agentrel_api.seed import create_key

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            create_key("perf-b@other.test", "admin", "perf-b")
        other = self.connect(buf.getvalue().strip().splitlines()[-1])
        self.demo(other)
        workers = self.procs.workers(2, self.args.concurrency)
        time.sleep(1.5)
        alone = self.wait(self.run(other, repeat=1))
        self.idle_queue()
        flood = self.run(self.api, repeat=self.args.flood_repeat)
        time.sleep(2)  # the flood's executions are queued
        behind = self.wait(self.run(other, repeat=1))
        flooded = self.wait(flood)
        for w in workers:
            self.procs.stop(w)
        self.report["fairness"] = {
            "small_run_alone": alone,
            "small_run_behind_other_workspace": behind,
            "other_workspace_flood": flooded,
            "slowdown": round(behind["wall_s"] / max(alone["wall_s"], 0.1), 1),
        }
        print(
            f"fairness: workspace B's {alone['executions']}-execution run took {alone['wall_s']} s alone, "
            f"{behind['wall_s']} s behind A's {flooded['executions']} executions"
        )

    def close(self) -> None:
        self.procs.stop_all()
        self.engine.dispose()


def machine(engine) -> dict[str, Any]:
    info: dict[str, Any] = {
        "when": datetime.now(UTC).isoformat(timespec="seconds"),
        "python": platform.python_version(),
        "os": f"{platform.system()} {platform.release()}",
        "cpus": os.cpu_count(),
    }
    with contextlib.suppress(Exception):
        if sys.platform == "darwin":

            def q(k: str) -> str:
                cmd = ["/usr/sbin/sysctl", "-n", k]
                return subprocess.run(cmd, capture_output=True, text=True).stdout.strip()  # noqa: S603

            info["cpu"] = q("machdep.cpu.brand_string")
            info["memory_gb"] = round(int(q("hw.memsize")) / 2**30)
    with engine.connect() as c:
        info["postgres"] = c.execute(text("SHOW server_version")).scalar()
    return info


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", default=",".join(STAGES), help="comma-separated stages")
    ap.add_argument("--traces", type=int, default=5000)
    ap.add_argument("--spans-per-trace", type=int, default=6)
    ap.add_argument("--traces-per-request", type=int, default=10)
    ap.add_argument("--ingest-clients", type=int, default=16)
    ap.add_argument("--api-processes", type=int, default=2)
    ap.add_argument("--monitor-workers", type=int, default=2)
    ap.add_argument("--concurrency", type=int, default=4, help="slots per worker process")
    ap.add_argument("--worker-counts", default="1,2,4")
    ap.add_argument("--repeat", type=int, default=10, help="repeats of the 15-scenario suite per run")
    ap.add_argument("--flood-repeat", type=int, default=20)
    ap.add_argument("--gate-calls", type=int, default=50)
    ap.add_argument("--json", type=Path, help="write the report here")
    ap.add_argument("--logs", type=Path, help="write each process's output to this directory")
    args = ap.parse_args()
    args.worker_counts = [int(x) for x in args.worker_counts.split(",")]

    url = os.environ.get("AGENTREL_DATABASE_URL", "")
    db = make_url(url).database if url else None
    if not db or not db.endswith("_perf"):
        sys.exit(f"refusing to run: database {db!r} does not end in _perf (set AGENTREL_DATABASE_URL)")
    stages = [s.strip() for s in args.only.split(",") if s.strip()]
    if unknown := set(stages) - set(STAGES):
        sys.exit(f"unknown stage(s): {', '.join(sorted(unknown))}")

    bench = Bench(args)
    try:
        bench.setup()
        for s in STAGES:
            if s in stages:
                getattr(bench, f"stage_{s}")()
    finally:
        bench.close()
    report = json.dumps(bench.report, indent=2, default=str)
    if args.json:
        args.json.write_text(report + "\n")
    print(report)


if __name__ == "__main__":
    main()
