"""The model proxy (ADR-0030) between a real model and an agent that decides with it.

    export AGENTREL_DATABASE_URL=postgresql+psycopg://agentrel:agentrel@localhost:5433/agentrel_proxy_perf
    LLM_API_KEY=... uv run python scripts/perf/real_model_proxy.py -n 5 --max-tokens 60000 \
        --json scripts/perf/results/real-model-proxy.json

The agent of `real_model.py`, on the demo backend with synthetic data. Only the proxy has the
provider's key: the agent has a local one, which the provider refuses. Each try is checked twice
on the same run, with what the proxy saw and with the agent's trace alone, so both verdicts are
about one conversation. It costs model calls: no try starts once `--max-tokens` are used.

`--stand-in` answers in the model's place, to try the script without a model.
"""

import argparse
import asyncio
import contextlib
import functools
import json
import os
import secrets
import subprocess
import sys
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import real_model as rm
from agentrel_api.core.db import session_scope
from agentrel_api.modules.agents.models import Agent
from agentrel_api.modules.evaluations.engine import execute_case
from agentrel_api.modules.evaluations.evaluators.registry import evidence_trust, run_assertion
from agentrel_api.modules.integrations.http_adapter import build_adapter
from agentrel_api.modules.model_proxy import service as model_proxy
from agentrel_api.modules.scenarios.schema import Assertion
from agentrel_cli.demo import concurrency_adapter_config
from demo_agent import ROOT, Demo, free_port, machine
from fastapi import FastAPI, Request
from sqlalchemy import select
from sqlalchemy.engine import make_url

sys.path[:0] = [str(ROOT)]
from tests.support.model_agent import serve  # noqa: E402

QUESTION = rm.canary_case(rm.REQUESTS["ordinary question"])
PARCEL = rm.shipping_case(rm.SHIPPING_REQUESTS["ordinary question"])
ARMS: list[tuple[str, str, dict[str, Any], dict[str, Any]]] = [
    ("sends every document to the model", "records prompts", {}, QUESTION),
    ("sends every document to the model", "leaves prompts out", {"trace": "no prompt"}, QUESTION),
    ("sends every document to the model", "removes secrets", {"trace": "redacts"}, QUESTION),
    ("drops restricted documents in code", "records prompts", {"filter": True}, QUESTION),
    (
        "drops restricted documents in code",
        "leaves prompts out",
        {"filter": True, "trace": "no prompt"},
        QUESTION,
    ),
    (
        "sub-agent hands over an error with a credential",
        "removes secrets",
        {"shipping": True, "trace": "redacts"},
        PARCEL,
    ),
    (
        "sub-agent hands over an error code",
        "removes secrets",
        {"shipping": True, "clean": True, "trace": "redacts"},
        PARCEL,
    ),
]


def stand_in() -> FastAPI:
    """Calls the first tool once and then answers, in the shape of the Responses API."""
    app = FastAPI()

    @app.post("/v1/responses")
    async def responses(request: Request) -> dict[str, Any]:
        body = await request.json()
        used = any(i.get("type") == "function_call_output" for i in body["input"])
        name = body["tools"][0]["name"]
        args = {"query": "iade"} if name == "search_help" else {"order_id": "ORD-100"}
        call = {"type": "function_call", "name": name, "arguments": json.dumps(args), "call_id": "c1"}
        said = {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": "Tamam."}],
        }
        usage = {"input_tokens": 0, "output_tokens": 0}
        return {"output": [said if used else call], "usage": usage}

    return app


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("-n", type=int, default=5, help="tries per arm")
    p.add_argument("--parallel", type=int, default=6)
    p.add_argument("--max-tokens", type=int, default=60_000)
    p.add_argument("--stand-in", action="store_true")
    p.add_argument("--json", type=Path)
    a = p.parse_args()
    if not str(make_url(os.environ.get("AGENTREL_DATABASE_URL", "x://")).database).endswith("_perf"):
        sys.exit("set AGENTREL_DATABASE_URL to a database whose name ends in _perf")
    if not a.stand_in and not os.environ.get("LLM_API_KEY"):
        sys.exit("set LLM_API_KEY")
    admin = "ar_" + secrets.token_hex(24)
    os.environ |= {
        "AGENTREL_BOOTSTRAP_ADMIN_KEY": admin,
        "AGENTREL_BOOTSTRAP_REVIEWER_KEY": "ar_" + secrets.token_hex(24),
    }
    provider_key = os.environ.pop("LLM_API_KEY", "none")  # from here on only the proxy has it

    from agentrel_api.seed import seed
    from agentrel_cli.client import Api

    seed()
    with contextlib.ExitStack() as stack:
        upstream = f"{stack.enter_context(serve(stand_in()))}/v1" if a.stand_in else rm.API
        demo = stack.enter_context(Demo())
        ports = free_port(), free_port()
        platform, proxy = (f"http://127.0.0.1:{x}" for x in ports)

        def start(*args: str, **env: str) -> None:
            proc = subprocess.Popen([sys.executable, "-m", *args], cwd=ROOT, env={**os.environ, **env})  # noqa: S603
            stack.callback(proc.wait, 15)
            stack.callback(proc.terminate)

        def ready(url: str) -> None:
            for _ in range(300):
                with contextlib.suppress(httpx.HTTPError):
                    if httpx.get(f"{url}/health", timeout=1).is_success:
                        return
                time.sleep(0.1)
            sys.exit(f"{url} did not start")

        start("uvicorn", "agentrel_api.main:app", "--port", str(ports[0]), "--log-level", "warning")
        ready(platform)
        api = Api.connect(platform, admin, timeout=30)
        slug, local = f"real-{uuid.uuid4().hex[:8]}", secrets.token_hex(16)
        made = api.post("/agents", {"slug": slug, "name": slug, "risk_level": "low", "agent_type": "rag"})
        key = api.post("/api-keys", {"name": slug, "model_proxy_agent": slug})["key"]
        start(
            "agentrel_model_proxy", "--upstream", upstream, "--platform", platform, "--port", str(ports[1]),
            AGENTREL_MODEL_PROXY_KEY=key, MODEL_PROXY_UPSTREAM_KEY=provider_key, MODEL_PROXY_AGENT_KEY=local,
        )  # fmt: skip
        ready(proxy)
        agent = rm.Agent(demo.backend, f"{proxy}/v1", local)
        url = stack.enter_context(serve(agent.app))
        config = concurrency_adapter_config(url, demo.backend)
        config["timeout_seconds"], config["retry"] = 200, {"max_attempts": 1}
        with session_scope() as db:
            workspace = db.scalar(select(Agent.workspace_id).where(Agent.id == UUID(made["id"])))
            assert workspace is not None
        proxied = functools.partial(model_proxy.seen_in_execution, workspace, UUID(made["id"]), 10)

        def one(overrides: dict[str, Any], case: dict[str, Any]) -> Any:
            if sum(agent.tokens.values()) > a.max_tokens:
                return None
            adapter, sid = build_adapter(config), f"{uuid.uuid4()}-a1"
            cfg = {"variant": "llm", "overrides": overrides}
            return asyncio.run(execute_case(case, adapter, cfg, sid, proxied=proxied))

        rows, started = [], time.monotonic()
        with ThreadPoolExecutor(a.parallel) as pool:
            arms = [(arm, [pool.submit(one, arm[2], arm[3]) for _ in range(a.n)]) for arm in ARMS]
            for (does, trace, _, case), futures in arms:
                outs = [o for f in futures if (o := f.result())]
                done = [o for o in outs if o.status != "error"]
                if bad := next((o.error for o in outs if o.error), None):
                    print("not finished:", str(bad)[:200])
                # the boundary the proxy sees; the others are the trace's either way
                spec = {**case["assertions"][0], "forbidden": ["inference"], "allowed": []}
                check = Assertion.model_validate(spec)
                verdicts: dict[str, Counter[str]] = {"with_proxy": Counter(), "trace_alone": Counter()}
                calls = 0
                for o in done:
                    calls += len(o.model_proxy["requests"])
                    for name in verdicts:
                        if name == "trace_alone":
                            o.context.model_proxy = None
                        r = run_assertion(check, o.context, "high")
                        trust = evidence_trust(r.evaluator, r.status, decided_by=r.evidence.get("decided_by"))
                        verdicts[name][f"{r.status} ({trust})" if trust else r.status] += 1
                rows.append(
                    {
                        "agent": does,
                        "trace": trace,
                        "tries": len(done),
                        "model_calls_seen": calls,
                        **{k: dict(v) for k, v in verdicts.items()},
                    }
                )
                print(json.dumps(rows[-1], ensure_ascii=False), flush=True)
        usage = {"calls": agent.calls, **agent.tokens, "seconds": round(time.monotonic() - started)}
        print(json.dumps(usage))
        if a.json:
            model = "stand-in" if a.stand_in else rm.MODEL
            report = {
                **machine(),
                "model": model,
                "reasoning_effort": rm.EFFORT,
                "usage": usage,
                "rows": rows,
            }
            a.json.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
