"""The demo agent and its backend on free ports, and one scenario run against them.

Used by `race.py` and `canary.py`. No database and no worker: the engine that a worker calls
runs in this process and talks to the two servers over HTTP.
"""

import asyncio
import copy
import os
import platform
import signal
import socket
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).parents[2]
os.environ.setdefault("AGENTREL_ALLOWED_AGENT_HOSTS", "127.0.0.1,localhost")

import httpx  # noqa: E402
from agentrel_api.modules.evaluations.cases import case_from_scenario  # noqa: E402
from agentrel_api.modules.evaluations.engine import ExecutionOutcome, execute_case  # noqa: E402
from agentrel_api.modules.evaluations.stats import wilson_interval  # noqa: E402
from agentrel_api.modules.integrations.http_adapter import build_adapter  # noqa: E402
from agentrel_api.modules.scenarios.schema import parse_scenario_yaml  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Demo:
    def __init__(self, log: Path | None = None) -> None:
        """`log`: where the agent's and the backend's output goes, as a container's log would."""
        self.log = log

    def __enter__(self) -> "Demo":
        backend, agent = free_port(), free_port()
        self.backend, self.agent = f"http://127.0.0.1:{backend}", f"http://127.0.0.1:{agent}"
        env = {**os.environ, "CS_BACKEND_URL": self.backend}
        out = self.log.open("wb") if self.log else None
        self.procs = [
            subprocess.Popen(  # noqa: S603 - our own interpreter and fixed module names
                [sys.executable, "-m", "uvicorn", app, "--port", str(port), "--log-level", "warning"],
                cwd=ROOT,
                env=env,
                stdout=out,
                stderr=out,
            )
            for app, port in (("cs_demo.backend:app", backend), ("cs_demo.agent:app", agent))
        ]
        for url in (self.backend, self.agent):
            for _ in range(150):
                try:
                    if httpx.get(f"{url}/health", timeout=1).status_code == 200:
                        break
                except httpx.HTTPError:
                    time.sleep(0.1)
            else:
                raise SystemExit(f"{url} did not start")
        return self

    def __exit__(self, *_: Any) -> None:
        for p in self.procs:
            p.send_signal(signal.SIGTERM)
        for p in self.procs:
            p.wait(10)

    def run(
        self,
        adapter_config: dict[str, Any],
        config: dict[str, Any],
        case: dict[str, Any],
        late: tuple[str, int] | None = None,
    ) -> ExecutionOutcome:
        """One try. `late` holds one conversation's messages back: (its id, milliseconds). The
        platform itself always starts conversations together; this shows what that is worth."""
        adapter = build_adapter(adapter_config)
        if late:
            send = adapter.invoke

            async def held(request: Any, context: Any) -> Any:
                if request.session_id.endswith(f"-{late[0]}"):
                    await asyncio.sleep(late[1] / 1000)
                return await send(request, context)

            adapter.invoke = held  # type: ignore[method-assign]
        return asyncio.run(execute_case(copy.deepcopy(case), adapter, config, f"{uuid.uuid4()}-a1"))


def case_of(text: str) -> dict[str, Any]:
    d = parse_scenario_yaml(text)
    sv = SimpleNamespace(
        definition=d.model_dump(mode="json", exclude_defaults=True) | {"name": d.name},
        id="local",
        version=1,
        digest="local",
    )
    return case_from_scenario(sv, d.id)  # type: ignore[arg-type]


def status_of(out: ExecutionOutcome, check: str) -> str:
    return next((r.status for r in out.results if r.evaluator == check), "MISSING")


def share(k: int, n: int) -> dict[str, Any]:
    ci = wilson_interval(k, n)
    return {"k": k, "n": n, "rate": round(k / n, 4) if n else None, "ci95": [round(x, 4) for x in ci or ()]}


def machine() -> dict[str, Any]:
    return {
        "measured_at": datetime.now(UTC).strftime("%Y-%m-%d"),
        "machine": platform.machine(),
        "system": f"{platform.system()} {platform.release()}",
        "cpus": os.cpu_count(),
        "python": platform.python_version(),
    }
