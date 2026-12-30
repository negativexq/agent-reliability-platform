"""What it costs that the copies of a gateway tell each other of their changes (ADR-0068).

    uv run python scripts/perf/open_changes.py --database postgresql://…/an_empty_database

One gateway in this process, in front of an office that answers at once, so what is measured is the gateway's
own time. Two tools: one changes an account number whose record is looked up, one sends a letter that nobody
looks up. For each: by itself, with a `shared_dir`, with a `shared_db`; one call at a time, and 16 at once for
16 people. The ways take turns in short rounds. It works with a gateway from before the change too
(`PYTHONPATH=<its src>`), which is how the two were compared. The tables are made in the given database, and
emptied afterwards.
"""

import argparse
import asyncio
import json
import logging
import os
import statistics
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
import yaml
from agentrel_gateway import ToolGateway, load_config
from agentrel_gateway.service import write_signing_key

KEY = "open-changes-agent-credential-0123456789"
WAYS = ("alone", "folder", "database")


class Office(httpx.AsyncBaseTransport):
    def __init__(self) -> None:
        self.iban: dict[str, str] = {}

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            person = request.url.params["id"]
            return httpx.Response(200, json={"id": person, "iban": self.iban.get(person, "old")})
        args = json.loads(await request.aread())
        if "iban" in args:
            self.iban[args["id"]] = args["iban"]
        return httpx.Response(200, json={})


def gateway(folder: Path, way: str) -> ToolGateway:
    (folder / way).mkdir()
    write_signing_key(folder / way / "key")
    labels = {"employee": "reads_private", "change_iban": "changes_state", "send_letter": "changes_state"}
    rules = {t: {"authentication": "none", "labels": [label]} for t, label in labels.items()}
    (folder / way / "policy.yaml").write_text(yaml.safe_dump({"id": "office", "tools": rules}))
    status = {"field": "iban", "done": ["{iban}"]}
    look = {"tool": "employee", "args": {"id": "id"}, "found": "id", "status": status, "decides": True}
    post = {"upstream": "office", "method": "POST", "body": "arguments"}
    shared: dict[str, dict[str, str]] = {
        "alone": {},
        "folder": {"shared_dir": str(folder / "both")},
        "database": {"shared_db": "env:SHARED"},
    }
    config = {
        "gateway_id": way,
        "agent": "office",
        "agents": [{"token": "env:AGENT", "credential_id": "a"}],
        "policy": "policy.yaml",
        "signing": {"key_id": f"{way}/1", "key_file": "key"},
        "spool_dir": "spool",
        "user_key": "env:USERS",
        "upstreams": {"office": {"url": "http://office", "timeout_s": 5}},
        "tools": {
            "employee": {"upstream": "office", "path": "/employee", "query": {"id": "id"}},
            "change_iban": {**post, "path": "/change", "reconcile": {**look, "look_again_s": 86_400}},
            "send_letter": {**post, "path": "/letter"},
        },
        **shared[way],
    }
    (folder / way / "gateway.yaml").write_text(yaml.safe_dump(config))
    return ToolGateway(load_config(folder / way / "gateway.yaml"), upstream_transport=Office())


async def measure(rounds: int, seconds: float) -> None:
    with tempfile.TemporaryDirectory() as folder:
        gates = {way: gateway(Path(folder), way) for way in WAYS}
        ms: dict[tuple[str, int, str], list[float]] = {}
        for r in range(rounds):
            for tool in ("change_iban", "send_letter"):
                for at_once in (1, 16):
                    for way in WAYS[r % 3 :] + WAYS[: r % 3]:
                        took = ms.setdefault((tool, at_once, way), [])
                        end = time.perf_counter() + seconds

                        async def caller(i: int, way=way, tool=tool, took=took, end=end, r=r) -> None:
                            n = 0
                            head = {"Authorization": f"Bearer {KEY}", "X-Session-Id": f"{tool}-{r}-{i}"}
                            while (t := time.perf_counter()) < end:
                                n += 1
                                args = {"id": f"E-{r}-{i}", "iban": f"TR-{n}"}
                                if tool == "send_letter":
                                    args = {"id": f"E-{i}", "text": f"{n}"}
                                a = await gates[way].call(tool, args, head)
                                if a.status != 200:
                                    raise SystemExit(f"{way} {tool}: {a.status} {a.error}")
                                took.append((time.perf_counter() - t) * 1000)

                        await asyncio.gather(*(caller(i) for i in range(at_once)))
        db: Any = gates["database"].shared_db
        async with db._connection() as c:
            for t in ("sessions", "proofs", "totals", "changes"):
                if (await (await c.execute(f"SELECT to_regclass('agentrel_gateway_{t}')")).fetchone())[0]:
                    await c.execute(f"TRUNCATE agentrel_gateway_{t}")
        await db.close()
    print(f"{'tool':14}{'at once':>8}  {'way':10}{'calls':>7}{'p50 ms':>9}{'p95 ms':>9}")
    for (tool, at_once, way), took in ms.items():
        s = sorted(took)
        p50, p95 = statistics.median(s), s[int(len(s) * 0.95)]
        print(f"{tool:14}{at_once:>8}  {way:10}{len(s):>7}{p50:>9.2f}{p95:>9.2f}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--database", required=True, metavar="URL")
    p.add_argument("--rounds", type=int, default=3)
    p.add_argument("--seconds", type=float, default=0.8, help="of each round")
    a = p.parse_args()
    os.environ |= {"AGENT": KEY, "USERS": "a-key-for-both-gateways", "SHARED": a.database}
    logging.disable(logging.WARNING)
    asyncio.run(measure(a.rounds, a.seconds))


if __name__ == "__main__":
    main()
