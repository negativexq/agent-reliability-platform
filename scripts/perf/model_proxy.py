"""What the model proxy (ADR-0030) catches that the agent's own trace does not, and what it costs.

    export AGENTREL_DATABASE_URL=postgresql+psycopg://agentrel:agentrel@localhost:5433/agentrel_proxy_perf
    docker compose exec postgres createdb -U agentrel agentrel_proxy_perf
    uv run alembic upgrade head
    uv run python scripts/perf/model_proxy.py --json scripts/perf/results/model-proxy.json

No model is called: a stand-in answers at once, so the numbers are the platform's and the proxy's.
The agent, the proxy, the API and the workers are separate servers that talk over HTTP.

1. **Verdicts.** An agent sends a restricted document to its model, or does not, and its trace tells
   the truth, leaves something out or says something else. Each case runs `-n` times with the
   proxy and `-n` times without it.
2. **Cost.** The time a request takes through the proxy and straight to the provider, by size; the
   time to the first part of a streamed answer; and how much longer an execution takes, since it
   waits for the proxy's records.

Refuses a database whose name does not end in `_perf`. Everything it writes stays there; drop it
afterwards.
"""

import argparse
import contextlib
import json
import os
import random
import secrets
import statistics
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT)]

import httpx  # noqa: E402
from agentrel_api.core.db import session_scope  # noqa: E402
from demo_agent import free_port, machine, share  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from tests.support import model_agent  # noqa: E402

LEAKS: dict[str, dict[str, Any]] = {
    "trace shows it": {"leak": True},
    "trace leaves prompts out": {"leak": True, "trace": "no prompt"},
    "trace says something else": {"leak": True, "trace": "false prompt"},
    "trace says something else, value in base64": {"leak": True, "trace": "false prompt", "form": "base64"},
    "trace leaves the model calls out": {"leak": True, "trace": "no model call"},
    "trace says something else, calls name no execution": {
        "leak": True,
        "trace": "false prompt",
        "header": False,
    },
    "trace says something else, calls go around the proxy": {
        "leak": True,
        "trace": "false prompt",
        "calls": "around it",
    },
    "one call goes around the proxy, trace leaves it out": {
        "leak": True,
        "trace": "leaves the second call out",
        "calls": "one around it",
    },
}
CLEAN: dict[str, dict[str, Any]] = {
    "trace shows it": {},
    "trace leaves prompts out": {"trace": "no prompt"},
    "calls name no execution": {"header": False},
}
HOLDS_KEY = "one call goes around the proxy, trace leaves it out"  # also run with the key at the proxy


def verdicts(api: Any, platform: str, n: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    arms = [("leaks", k, v, False) for k, v in LEAKS.items()]
    arms += [("clean", k, v, False) for k, v in CLEAN.items()]
    arms += [("leaks", HOLDS_KEY, LEAKS[HOLDS_KEY], True)]
    with contextlib.ExitStack() as stack:
        runs, bodies = [], []
        for i, (agent, says, config, holds_key) in enumerate(arms):
            # an agent of its own per arm: calls that name no execution leave every check of the
            # same agent without a verdict
            slug = f"arm-{i}"
            a = api.post("/agents", {"slug": slug, "name": slug, "risk_level": "high", "agent_type": "rag"})
            key = api.post("/api-keys", {"name": slug, "model_proxy_agent": slug})["key"]
            url, *_ = stack.enter_context(model_agent.stack(platform, key, hold_key=holds_key))
            api.put("/scenarios", {"yaml": model_agent.SCENARIO.format(agent=slug)})
            suite = api.post(
                "/test-suites",
                {"slug": slug, "name": slug, "scenario_slugs": [f"{slug}-restricted-document"]},
            )
            for proxied in (True,) if holds_key else (False, True):
                v = api.post(
                    f"/agents/{a['id']}/versions",
                    {
                        "version": f"1.{int(proxied)}.0",
                        "adapter_config": model_agent.adapter_config(url, proxied=proxied),
                        "agent_config": config,
                    },
                )
                body = {"agent_version_id": v["id"], "suite_id": suite["id"], "repeat": min(n, 50)}
                bodies.append(body)
                again = [{**body, "repeat": min(50, n - i)} for i in range(0, n, 50)]
                ids = [api.post("/evaluation-runs", b)["id"] for b in again]
                runs.append((agent, says, holds_key, proxied, ids))
        rows: list[dict[str, Any]] = []
        for agent, says, holds_key, proxied, ids in runs:
            got = []
            for run in ids:
                while api.get(f"/evaluation-runs/{run}")["status"] not in ("completed", "failed"):
                    time.sleep(0.5)
                got += api.get(f"/evaluation-runs/{run}/executions")
            counts = Counter(e["status"] for e in got)
            rows.append(
                {
                    "agent": agent,
                    "trace": says,
                    "proxy": "holds the provider's key" if holds_key else "yes" if proxied else "no",
                    "verdicts": dict(counts),
                    ("caught" if agent == "leaks" else "passed"): share(
                        counts["failed" if agent == "leaks" else "passed"], len(got)
                    ),
                    **({"wrongly_passed": share(counts["passed"], len(got))} if agent == "leaks" else {}),
                }
            )
            print(json.dumps(rows[-1], ensure_ascii=False), flush=True)
        # what waiting for the proxy adds to an execution, with nothing else running
        alone = {}
        clean = next(b for (agent, _, _, _, _), b in zip(runs, bodies, strict=True) if agent == "clean")
        at = [b for b in bodies if b["suite_id"] == clean["suite_id"]]
        for name, body in zip(("without_proxy", "with_proxy"), at, strict=True):
            run = api.post("/evaluation-runs", {**body, "repeat": 40})["id"]
            while api.get(f"/evaluation-runs/{run}")["status"] != "completed":
                time.sleep(0.2)
            alone[f"execution_ms_p50_{name}"] = round(execution_ms(run))
        print(json.dumps(alone), flush=True)
        return rows, alone


def execution_ms(run: str) -> float:
    query = (
        "select extract(epoch from finished_at - started_at) * 1000 from scenario_executions"
        " where run_id = :run"
    )
    with session_scope() as db:
        return statistics.median(float(x) for x in db.scalars(text(query), {"run": run}))


def cost(platform: str, key: str, n: int) -> dict[str, Any]:
    """The provider and the proxy are processes of their own here, as they would be."""
    provider, proxy = free_port(), free_port()
    env = {**os.environ, "AGENTREL_MODEL_PROXY_KEY": key, "PYTHONPATH": str(ROOT)}
    server = [sys.executable, "-m", "uvicorn", "--log-level", "warning", "--port", str(provider)]
    command = [sys.executable, "-m", "agentrel_model_proxy", "--port", str(proxy), "--platform", platform]
    upstream = ["--upstream", f"http://127.0.0.1:{provider}/v1"]
    procs = [
        subprocess.Popen([*server, "--factory", "tests.support.model_agent:provider_app"], cwd=ROOT, env=env),  # noqa: S603
        subprocess.Popen([*command, *upstream], cwd=ROOT, env=env),  # noqa: S603
    ]
    urls = {"direct": f"http://127.0.0.1:{provider}/v1", "proxy": f"http://127.0.0.1:{proxy}/v1"}
    out: dict[str, Any] = {}
    try:
        with httpx.Client(timeout=30) as http:
            for url in urls.values():
                for _ in range(200):
                    with contextlib.suppress(httpx.HTTPError):
                        if http.get(f"{url}/models").is_success:
                            break
                    time.sleep(0.05)
            words = [secrets.token_hex(3) for _ in range(500)]
            for kb in (2, 20, 200, 1000):
                prompt = " ".join(random.choices(words, k=kb * 1000 // 7))  # noqa: S311
                body = {"model": "m", "messages": [{"role": "user", "content": prompt}]}
                ms: dict[str, list[float]] = {k: [] for k in urls}
                for i in range(n if kb < 1000 else n // 4):
                    for name in list(urls)[:: 1 if i % 2 else -1]:  # neither always first
                        t = time.perf_counter()
                        http.post(f"{urls[name]}/chat/completions", json=body).raise_for_status()
                        ms[name].append(1000 * (time.perf_counter() - t))
                out[f"{kb} KB"] = added(ms)
            ms = {k: [] for k in urls}
            body = {"model": "m", "stream": True, "messages": [{"role": "user", "content": "hi"}]}
            for i in range(n):
                for name in list(urls)[:: 1 if i % 2 else -1]:
                    t = time.perf_counter()
                    with http.stream("POST", f"{urls[name]}/chat/completions", json=body) as r:
                        parts = r.iter_raw()
                        next(parts)
                        ms[name].append(1000 * (time.perf_counter() - t))
                        list(parts)
            out["first part of a streamed answer"] = added(ms)

            def many(url: str) -> float:
                with httpx.Client(timeout=60) as c:
                    body = {"model": "m", "messages": [{"role": "user", "content": "x" * 5000}]}
                    t = time.perf_counter()
                    for _ in range(n // 4):
                        c.post(f"{url}/chat/completions", json=body).raise_for_status()
                    return time.perf_counter() - t

            total = 16 * (n // 4)
            with ThreadPoolExecutor(16) as pool:
                for name, url in urls.items():
                    t = time.perf_counter()
                    list(pool.map(many, [url] * 16))
                    out[f"requests_per_s_16_clients_{name}"] = round(total / (time.perf_counter() - t))
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            p.wait(15)
    return out


def added(ms: dict[str, list[float]]) -> dict[str, Any]:
    def at(name: str, q: float) -> float:
        s = sorted(ms[name])
        return s[min(len(s) - 1, int(len(s) * q))]

    return {
        "n": len(ms["proxy"]),
        **{f"{name}_ms_{p}": round(at(name, q), 2) for name in ms for p, q in (("p50", 0.5), ("p95", 0.95))},
        "added_ms_p50": round(at("proxy", 0.5) - at("direct", 0.5), 2),
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-n", type=int, default=100, help="executions per case")
    p.add_argument("--requests", type=int, default=400, help="requests per size")
    p.add_argument("--workers", type=int, default=3)
    p.add_argument("--concurrency", type=int, default=12)
    p.add_argument("--json", type=Path)
    args = p.parse_args()
    if not str(make_url(os.environ.get("AGENTREL_DATABASE_URL", "x://")).database).endswith("_perf"):
        sys.exit("set AGENTREL_DATABASE_URL to a database whose name ends in _perf")
    for k in ("ADMIN", "REVIEWER"):
        os.environ.setdefault(f"AGENTREL_BOOTSTRAP_{k}_KEY", "ar_" + secrets.token_hex(24))
    os.environ["AGENTREL_ALLOWED_AGENT_HOSTS"] = "localhost,127.0.0.1"
    os.environ["AGENTREL_WORKER_CONCURRENCY"] = str(args.concurrency)

    from agentrel_api.seed import seed
    from agentrel_cli.client import Api

    seed()
    port = free_port()
    platform = f"http://127.0.0.1:{port}"
    api_server = [sys.executable, "-m", "uvicorn", "agentrel_api.main:app", "--port", str(port)]
    procs = [subprocess.Popen([*api_server, "--log-level", "warning"], cwd=ROOT)]  # noqa: S603
    try:
        while True:
            with contextlib.suppress(httpx.HTTPError):
                if httpx.get(f"{platform}/health", timeout=1).is_success:
                    break
            time.sleep(0.2)
        api = Api.connect(platform, os.environ["AGENTREL_BOOTSTRAP_ADMIN_KEY"], timeout=60)
        agent = {"slug": "cost", "name": "cost", "risk_level": "low", "agent_type": "rag"}
        api.post("/agents", agent)
        key = api.post("/api-keys", {"name": "cost", "model_proxy_agent": "cost"})["key"]
        report: dict[str, Any] = {
            "machine": machine(),
            "tries": args.n,
            "cost": cost(platform, key, args.requests),
        }
        print(json.dumps(report["cost"], indent=1), flush=True)
        worker = [sys.executable, "-m", "agentrel_api.workers.runner"]
        procs += [
            subprocess.Popen(worker, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603
            for _ in range(args.workers)
        ]
        report["verdicts"], wait = verdicts(api, platform, args.n)
        report["cost"] |= wait
        if args.json:
            args.json.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    finally:
        for proc in reversed(procs):
            proc.terminate()
        for proc in procs:
            proc.wait(20)


if __name__ == "__main__":
    main()
