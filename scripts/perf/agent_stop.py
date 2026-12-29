"""How long an agent goes on after somebody pressed stop, and what holds without the platform (ADR-0056).

    docker compose exec postgres createdb -U agentrel agentrel_stop_perf
    uv run python scripts/perf/agent_stop.py \\
        --database postgresql+psycopg://agentrel:agentrel@localhost:5433/agentrel_stop_perf \\
        --json scripts/perf/results/agent-stop.json
    docker compose exec postgres dropdb -U agentrel agentrel_stop_perf

Real processes: the platform's API, the demo backend and three gateways of one agent. The agent calls a tool
through each of them without a pause. Somebody stops it and lets it go on, again and again, at any moment of
the two seconds between two questions of a gateway. Per gateway and round:

- `stop_to_last_call_ms`: from the click to the last call that was still let out,
- `stop_to_confirmed_ms`: from the click to the platform showing that this gateway holds it (signed),
- `go_on_to_first_call_ms`: from the second click to the first call that is let out again.

Then the platform is killed while the agent is stopped, one gateway is started anew without it, and every
call has to be refused. The database is given empty, and its name must end in `_perf`.
"""

import argparse
import asyncio
import json
import os
import random
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
import yaml
from agentrel_gateway.service import write_signing_key
from demo_agent import machine
from gateway import dist
from shared_sessions import DEMO, ROOT, start

AGENT_KEY = "perf-agent-credential-0123456789"
ADMIN = "ar_perf_admin_key_0000000000000000000000000000000"
API, BACKEND, GATEWAYS = 8380, 8381, (8382, 8383, 8384)
AWAY_S = 6


async def up(c: httpx.AsyncClient, url: str) -> None:
    for _ in range(150):
        try:
            if (await c.get(f"{url}/health")).status_code < 500:
                return
        except httpx.TransportError:
            pass
        await asyncio.sleep(0.1)
    raise SystemExit(f"{url} did not start")


def serve(d: Path, port: int, env: dict[str, str]) -> subprocess.Popen[bytes]:
    args = ["agentrel_gateway", "serve", "--config", str(d / "gateway.yaml"), "--port", str(port)]
    return start(args, env, d / f"log-{time.monotonic_ns()}")


async def calls(
    c: httpx.AsyncClient, port: int, out: list[tuple[float, float, int]], end: asyncio.Event
) -> None:
    head = {"Authorization": f"Bearer {AGENT_KEY}", "X-Session-Id": f"s{port}", "X-Sandbox-Id": f"s{port}"}
    while not end.is_set():
        began = time.monotonic()
        try:
            r = await c.post(
                f"http://127.0.0.1:{port}/tools/get_session", json={"arguments": {}}, headers=head
            )
        except httpx.TransportError:  # its gateway is being ended
            return
        out.append((began, time.monotonic(), r.status_code))


async def measure(base: Path, database: str, rounds: int) -> dict[str, Any]:
    env = {
        **os.environ,
        "AGENTREL_DATABASE_URL": database,
        "AGENTREL_BOOTSTRAP_ADMIN_KEY": ADMIN,
        "AGENTREL_ENVIRONMENT": "development",
        "AGENTREL_API_REQUESTS_PER_MINUTE": "0",
        "CS_GATEWAY_AGENT_KEY": AGENT_KEY,
        "CS_GATEWAY_TOKEN_KEY": secrets.token_hex(24),
        "CS_HELPDESK_CLIENT_SECRET": secrets.token_hex(24),
    }
    for args in (["-m", "alembic", "upgrade", "head"], ["-c", "from agentrel_api.seed import seed; seed()"]):
        subprocess.run([sys.executable, *args], env=env, cwd=ROOT, check=True, capture_output=True)  # noqa: S603
    quiet = ["--log-level", "warning"]
    api = start(["uvicorn", "agentrel_api.main:app", "--port", str(API), *quiet], env, base / "api")
    programs = [
        api,
        start(["uvicorn", "cs_demo.backend:app", "--port", str(BACKEND), *quiet], env, base / "b"),
    ]
    end = asyncio.Event()
    try:
        async with httpx.AsyncClient(timeout=30, limits=httpx.Limits(max_connections=50)) as c:
            await asyncio.gather(up(c, f"http://127.0.0.1:{API}"), up(c, f"http://127.0.0.1:{BACKEND}"))
            v1, mine = f"http://127.0.0.1:{API}/api/v1", {"Authorization": f"Bearer {ADMIN}"}

            async def ask(method: str, path: str, body: Any = None) -> Any:
                r = await c.request(method, v1 + path, json=body, headers=mine)
                if r.status_code >= 400:
                    raise SystemExit(f"{method} {path}: {r.status_code} {r.text[:300]}")
                return r.json()

            slug = f"stop-{secrets.token_hex(3)}"
            agent = {"slug": slug, "name": slug, "risk_level": "high", "agent_type": "tool_calling"}
            stops = f"/agents/{(await ask('POST', '/agents', agent))['id']}/stops"

            raw = yaml.safe_load((DEMO / "gateway/gateway.yaml").read_text())
            raw |= {"policy": str(DEMO / "src/cs_demo/guardrails.yaml"), "tool_definitions": None}
            raw |= {"subject": None, "spool_dir": "spool"}
            raw["upstreams"]["backend"]["url"] = f"http://127.0.0.1:{BACKEND}"
            raw["mcp_servers"]["helpdesk"]["url"] = f"http://127.0.0.1:{BACKEND}/mcp"
            raw["mcp_servers"]["helpdesk"]["auth"]["issuer"] = f"http://127.0.0.1:{BACKEND}"
            raw["platform"] = {"url": f"http://127.0.0.1:{API}", "api_key": "env:PERF_GATEWAY_KEY"}
            started: dict[int, tuple[Path, dict[str, str]]] = {}
            names = {port: f"{slug}-{port}" for port in GATEWAYS}
            for port, name in names.items():
                d = base / name
                d.mkdir()
                public = write_signing_key(d / "gateway.key")
                key = {"key_id": f"{name}/1", "public_key": public, "custody": "file"}
                reg = await ask("POST", "/gateways", {"name": name, "agent": slug, "keys": [key]})
                signing = {"key_id": f"{name}/1", "key_file": "gateway.key"}
                (d / "gateway.yaml").write_text(
                    yaml.safe_dump({**raw, "gateway_id": name, "signing": signing})
                )
                started[port] = (d, {**env, "PERF_GATEWAY_KEY": reg["api_key"]})
                programs.append(serve(d, port, started[port][1]))
            await asyncio.gather(*(up(c, f"http://127.0.0.1:{p}") for p in GATEWAYS))

            for p in GATEWAYS:
                fresh = f"http://127.0.0.1:{BACKEND}/sandboxes/s{p}/reset"
                (await c.post(fresh, json={"enforcement": "legacy"})).raise_for_status()
            done: dict[int, list[tuple[float, float, int]]] = {p: [] for p in GATEWAYS}
            loops = [asyncio.create_task(calls(c, p, done[p], end)) for p in GATEWAYS]
            found: dict[str, list[float]] = {k: [] for k in ("last", "confirmed", "first")}

            async def until(ports: dict[int, float], ok: Any) -> None:
                while missing := [p for p in GATEWAYS if p not in ports]:
                    state = {g["name"]: g for g in (await ask("GET", stops))["gateways"]}
                    ports |= {p: time.monotonic() for p in missing if ok(state[names[p]])}
                    await asyncio.sleep(0.02)

            async def press(path: str) -> tuple[float, Any]:
                await asyncio.sleep(random.uniform(0, 2))  # noqa: S311
                return time.monotonic(), await ask("POST", path, {"reason": "measured"})

            await asyncio.sleep(1)
            for _ in range(rounds):
                stopped, state = await press(stops)
                held: dict[int, float] = {}
                await until(held, lambda g: g["holds"])
                going, _ = await press(f"{stops}/{state['active']['id']}/end")
                await until({}, lambda g: not g["holds"])
                await asyncio.sleep(0.3)  # the calls that were let out have their answer
                for p in GATEWAYS:
                    if odd := {s for _, _, s in done[p]} - {200, 403}:
                        raise SystemExit(f"the calls were answered with {odd}")
                    let_out = [b for b, _, s in done[p] if s == 200]
                    before = [b for b in let_out if stopped <= b < going]
                    found["last"].append(1000 * (max(before, default=stopped) - stopped))
                    found["confirmed"].append(1000 * (held[p] - stopped))
                    found["first"].append(1000 * (min(b for b in let_out if b >= going) - going))
                    if late := [b for b in before if b > held[p]]:
                        raise SystemExit(
                            f"{len(late)} calls let out by a gateway that had confirmed the stop"
                        )

            _, state = await press(stops)
            await until({}, lambda g: g["holds"])
            api.kill()
            api.wait()
            port = GATEWAYS[0]
            again = programs[2]
            again.terminate()
            again.wait(timeout=20)
            loops[0].cancel()
            programs.append(serve(*(started[port][0], port, started[port][1])))
            await up(c, f"http://127.0.0.1:{port}")
            loops[0] = asyncio.create_task(calls(c, port, done[port], end))
            since = time.monotonic()
            await asyncio.sleep(AWAY_S)
            end.set()
            await asyncio.gather(*loops, return_exceptions=True)
            away = [s for p in GATEWAYS for b, _, s in done[p] if b >= since]
            running = [1000 * (e - b) for p in GATEWAYS for b, e, s in done[p] if s == 200]
            refused = [1000 * (e - b) for p in GATEWAYS for b, e, s in done[p] if s == 403]
            return {
                "gateways": len(GATEWAYS),
                "rounds": rounds,
                "stop_to_last_call_ms": dist(found["last"]),
                "stop_to_confirmed_ms": dist(found["confirmed"]),
                "go_on_to_first_call_ms": dist(found["first"]),
                "calls": {"let_out": len(running), "refused": len(refused)},
                "call_ms": {"let_out": dist(running), "refused": dist(refused)},
                "platform_away": {"calls": len(away), "refused": away.count(403)},
            }
    finally:
        end.set()
        for p in programs:
            p.terminate()
        for p in programs:
            p.wait(timeout=20)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--database", required=True)
    ap.add_argument("--rounds", type=int, default=9)
    ap.add_argument("--json", type=Path)
    a = ap.parse_args()
    if not a.database.endswith("_perf"):
        raise SystemExit("the database's name must end in _perf")
    with tempfile.TemporaryDirectory() as d:
        out = {**machine(), **asyncio.run(measure(Path(d), a.database, a.rounds))}
    print(json.dumps(out, indent=2))
    if a.json:
        a.json.write_text(json.dumps(out, indent=2) + "\n")


if __name__ == "__main__":
    main()
