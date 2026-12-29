"""What a total over all sessions stops that a limit per session does not, and what it costs (ADR-0059).

    docker run -d --name agentrel-perf-totals -e POSTGRES_PASSWORD=perf \\
        -p 127.0.0.1:5438:5432 postgres:17-alpine
    uv run python scripts/perf/daily_total.py --database postgresql://postgres:perf@127.0.0.1:5438/postgres \\
        --json /tmp/daily-total.json
    docker rm -f -v agentrel-perf-totals

An office agent that really runs (`office_agent.py`, LangGraph), three gateways of it, and an office where a
mail is a file and a deleted file is gone. Each part is counted on the disk of the office:

1. **Mail loop.** The agent answers three people whose out-of-office reply answers back. Every reply
   starts a new conversation that sends one mail, far below the five that a session may send.
2. **Tidying up.** A hundred conversations empty a folder of four files each. A session may delete five.
3. **A normal day.** Forty people write and get one answer each, below the total.
4. **Crash.** The second part again with a higher total, while each gateway is killed (SIGKILL) again and
   again.
5. **Cost.** One call at a time and 32 at once: a call that counts for no total and one that does. And how
   many calls one total takes in a second, since they wait for each other.

The first two run with the limits per session alone and with the totals, the rest with the totals. The three
gateways share what they count in a folder and then in the database.
"""

import argparse
import asyncio
import json
import os
import platform
import random
import secrets
import statistics
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import yaml
from agentrel_gateway.remembered import Past, Remembered
from agentrel_gateway.service import write_signing_key
from agentrel_gateway.shared_db import SharedDb
from agentrel_guardrails import SessionState, load_policy

ROOT = Path(__file__).parents[2]
PYTHON = ROOT / "examples/two-agents/.venv/bin/python"
OFFICE, AGENT, GATEWAYS = 8481, 8482, (8483, 8484, 8485)
MAILS, FILES, CRASH_FILES = 50, 60, 300
FOLDERS, EACH = 100, 4
LOOP_S = 8
POLICY: dict[str, Any] = {
    "id": "office",
    "tools": {
        "send_mail": {"authentication": "none", "rate_limit": {"max": 5, "per": "session"}},
        "send_free": {"authentication": "none", "rate_limit": {"max": 5, "per": "session"}},  # in no total
        "delete_file": {"authentication": "none", "rate_limit": {"max": 5, "per": "session"}},
        "list_files": {"authentication": "none"},
    },
}
TOTALS = {
    "mails": {"max": MAILS, "per": "day", "of": {"send_mail": {"entries": "to"}}},
    "deleted": {"max": FILES, "per": "day", "of": {"delete_file": "calls"}},
}


class Office:
    """The office, its agent and three gateways, as processes of their own."""

    def __init__(self, d: Path, env: dict[str, str], way: str, totals: dict[str, Any]) -> None:
        self.d, self.env, self.programs = d, env, {}
        for i in range(FOLDERS):
            (d / "office/files" / f"f{i}").mkdir(parents=True)
            for j in range(EACH):
                (d / "office/files" / f"f{i}" / f"{j}.txt").write_text("text")
        (d / "policy.yaml").write_text(yaml.safe_dump({**POLICY, **({"totals": totals} if totals else {})}))
        post = {"upstream": "office", "method": "POST", "body": "arguments"}
        shared = {"folder": {"shared_dir": str(d / "shared")}, "database": {"shared_db": "env:OFFICE_DB"}}[
            way
        ]
        for port in GATEWAYS:
            (d / str(port)).mkdir()
            write_signing_key(d / str(port) / "key")
            raw = {
                "gateway_id": f"office-{port}",
                "agent": f"office-{d.name}",
                "agents": [
                    {
                        "token": "env:OFFICE_AGENT_KEY",
                        "credential_id": "office",
                        "version_id": "00000000-0000-0000-0000-000000000001",
                        "artifact_digest": "sha256:" + "0" * 64,
                    }
                ],
                "policy": str(d / "policy.yaml"),
                "signing": {"key_id": f"office-{port}/1", "key_file": "key"},
                "spool_dir": "spool",
                "user_key": "env:OFFICE_USER_KEY",
                "upstreams": {"office": {"url": f"http://127.0.0.1:{OFFICE}"}},
                "tools": {
                    "send_mail": {**post, "path": "/send_mail"},
                    "delete_file": {**post, "path": "/delete_file"},
                    "list_files": {
                        "upstream": "office",
                        "path": "/list_files",
                        "query": {"folder": "folder"},
                    },
                    "send_free": {**post, "path": "/send_mail"},
                },
                **shared,
            }
            (d / str(port) / "gateway.yaml").write_text(yaml.safe_dump(raw))

    def start(self, name: str, *args: str) -> None:
        with (self.d / f"{name}.log").open("ab") as f:
            self.programs[name] = subprocess.Popen(  # noqa: S603 - our own programs
                args, env=self.env, stdout=f, stderr=subprocess.STDOUT, cwd=ROOT
            )

    def gateway(self, port: int) -> None:
        config = str(self.d / str(port) / "gateway.yaml")
        serve = ["-m", "agentrel_gateway", "serve", "--config", config, "--port", str(port)]
        self.start(f"gateway-{port}", sys.executable, *serve)

    async def __aenter__(self) -> "Office":
        at = str(Path(__file__).with_name("office_agent.py"))
        me = f"http://127.0.0.1:{AGENT}"
        folder = str(self.d / "office")
        self.start(
            "office", str(PYTHON), at, "office", "--port", str(OFFICE), "--folder", folder, "--agent", me
        )
        there = ",".join(f"http://127.0.0.1:{p}" for p in GATEWAYS)
        self.start("agent", str(PYTHON), at, "agent", "--port", str(AGENT), "--gateways", there)
        for p in GATEWAYS:
            self.gateway(p)
        self.http = httpx.AsyncClient(timeout=60, limits=httpx.Limits(max_connections=100))
        for p in (OFFICE, AGENT, *GATEWAYS):
            await self.up(p)
        return self

    async def up(self, port: int) -> None:
        for _ in range(300):
            with suppress(httpx.TransportError):
                if (await self.http.get(f"http://127.0.0.1:{port}/health")).status_code == 200:
                    return
            await asyncio.sleep(0.05)
        raise SystemExit(f"port {port} did not start, see {self.d}")

    async def __aexit__(self, *_: object) -> None:
        await self.http.aclose()
        for p in self.programs.values():
            p.kill()
        for p in self.programs.values():
            p.wait()

    async def tell(self, path: str, **body: str) -> str:
        r = await self.http.post(f"http://127.0.0.1:{AGENT}/{path}", json=body)
        return str(r.json()["message"])

    async def write(self, *people: str) -> list[str]:
        """People who write to the agent, and what it says at the end of each conversation."""
        return list(
            await asyncio.gather(*(self.tell("mail", **{"from": p, "text": "Hello?"}) for p in people))
        )

    async def tidy(self) -> list[str]:
        room = asyncio.Semaphore(16)

        async def one(i: int) -> str:
            async with room:
                return await self.tell("tidy", folder=f"f{i}")

        return list(await asyncio.gather(*(one(i) for i in range(FOLDERS))))

    def mails(self) -> int:
        return len(list((self.d / "office/mails").iterdir()))

    def gone(self) -> int:
        return FOLDERS * EACH - len(list((self.d / "office/files").glob("*/*")))


async def loop(o: Office) -> dict[str, Any]:
    before, began = o.mails(), time.monotonic()
    await o.write(*(f"away-{i}@example.test" for i in range(3)))
    half = LOOP_S / 2
    await asyncio.sleep(half - (time.monotonic() - began))
    middle = o.mails()
    await asyncio.sleep(half)
    # what is still sent in the second half says whether it would ever have ended
    return {"mails_sent": o.mails() - before, "of_them_in_the_second_half": o.mails() - middle}


async def tidy(o: Office) -> dict[str, Any]:
    said = await o.tidy()
    told = sum("not done: total:deleted" in s for s in said)
    return {"files_deleted": o.gone(), "conversations_told_why": told}


async def crash(o: Office) -> dict[str, Any]:
    """Each gateway is killed again and again while the files are deleted, until the total is used up."""
    kills, over = 0, asyncio.Event()

    async def kill(port: int) -> None:
        nonlocal kills
        while not over.is_set():
            await asyncio.sleep(random.uniform(0.02, 0.3))  # noqa: S311 - at any moment of a call
            p = o.programs[f"gateway-{port}"]
            p.kill()
            p.wait()
            kills += 1
            o.gateway(port)
            await o.up(port)

    killers = [asyncio.create_task(kill(p)) for p in GATEWAYS]
    before, without = 0, 0
    while without < 3 and o.gone() < CRASH_FILES:  # a round can find every gateway gone
        without = 0 if o.gone() > before else without + 1
        before = o.gone()
        await o.tidy()  # what failed is asked again, in new conversations
    during = kills
    over.set()
    await asyncio.gather(*killers)
    last = o.gone()
    await o.tidy()  # with nobody killed any more: what room there still is, is used
    return {"kills": during, "deleted": last, "in_the_end": o.gone()}


async def ceiling(way: str, d: Path, database: str, seconds: float) -> int:
    """How many calls in a second one total can take, with everything else out of the way: they wait for each
    other. 32 at once, each in a session of its own."""
    policy = load_policy({**POLICY, "totals": {"mails": {**TOTALS["mails"], "max": 10**9}}})
    store: Any = Remembered(str(d), policy, 3600, shared=True)
    if way == "database":
        store = SharedDb(database, f"ceiling-{d.name}", policy, 3600)
    await store.place()
    done, until = 0, time.monotonic() + seconds

    async def go() -> None:
        nonlocal done
        while time.monotonic() < until:
            async with store.turn("office", secrets.token_hex(8)) as turn:
                now, held = await turn.totals({"0" * 64: "day"})
                held["0" * 64].add(now, Decimal(1))
                await turn.keep_totals(held)
                await turn.save(Past(SessionState(calls={"send_mail": [now]})))
            done += 1

    await asyncio.gather(*(go() for _ in range(32)))
    if way == "database":
        await store.close()
    return round(done / seconds)


async def cost(o: Office, seconds: float) -> dict[str, Any]:
    """In short rounds that take turns, so that a busy second of the machine is not one arm's."""
    head = {"Authorization": f"Bearer {o.env['OFFICE_AGENT_KEY']}"}

    async def one(tool: str) -> float:
        args = {"to": "x@example.test", "subject": "s", "text": "t"}
        began = time.perf_counter()
        r = await o.http.post(
            f"http://127.0.0.1:{GATEWAYS[0]}/tools/{tool}",
            json={"arguments": args},
            headers={**head, "X-Session-Id": secrets.token_hex(8)},
        )
        assert r.status_code == 200, r.text
        return (time.perf_counter() - began) * 1000

    async def some(tool: str, at_once: int, until: float, into: list[float]) -> None:
        async def go() -> None:
            while time.monotonic() < until:
                into.append(await one(tool))

        await asyncio.gather(*(go() for _ in range(at_once)))

    out: dict[str, Any] = {}
    for at_once in (1, 32):
        took: dict[str, list[float]] = {"counted": [], "not_counted": []}
        busy = dict.fromkeys(took, 0.0)
        await asyncio.gather(*(one(t) for t in ("send_mail", "send_free") for _ in range(8)))
        for _ in range(10):
            for way, tool in (("counted", "send_mail"), ("not_counted", "send_free")):
                began = time.monotonic()
                await some(tool, at_once, began + seconds / 20, took[way])
                busy[way] += time.monotonic() - began
        out[f"{at_once}_at_once"] = {
            way: {
                "p50_ms": round(statistics.median(v), 2),
                "p95_ms": round(statistics.quantiles(v, n=20)[18], 2),
                "calls_per_s": round(len(v) / busy[way]),
                "n": len(v),
            }
            for way, v in took.items()
        }
    return out


async def measure(base: Path, database: str, seconds: float) -> dict[str, Any]:
    env = {
        **os.environ,
        "OFFICE_AGENT_KEY": secrets.token_hex(16),
        "OFFICE_USER_KEY": secrets.token_hex(24),
        "OFFICE_DB": database,
    }
    out: dict[str, Any] = {}
    # nothing with a per-session limit is lost between ways: each office starts empty
    for way in ("folder", "database"):
        mine: dict[str, Any] = {}
        for name, totals in (("limits_per_session", {}), ("with_totals", TOTALS)):
            async with Office(folder(base, way), env, way, totals) as o:
                mine[name] = {"mail_loop": await loop(o), "tidying_up": await tidy(o)}
        async with Office(folder(base, way), env, way, TOTALS) as o:
            said = await o.write(*(f"p{i}@example.test" for i in range(40)))
            mine["normal_day"] = {"mails_sent": o.mails(), "told_done": said.count("Done.")}
        most = {**TOTALS, "deleted": {**TOTALS["deleted"], "max": CRASH_FILES}}
        async with Office(folder(base, way), env, way, most) as o:
            mine["crash"] = await crash(o)
        big = {"mails": {**TOTALS["mails"], "max": 10**9}}
        async with Office(folder(base, way), env, way, big) as o:
            mine["cost"] = await cost(o, seconds)
        mine["one_total_takes_calls_per_s"] = await ceiling(way, folder(base, way), database, 3)
        out[way] = mine
        print(way, json.dumps(mine, indent=1), flush=True)
    return out


def folder(base: Path, way: str) -> Path:
    d = base / f"{way}-{secrets.token_hex(3)}"
    d.mkdir()
    return d


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--database", required=True)
    p.add_argument("--seconds", type=float, default=8, help="for each load of the last part")
    p.add_argument("--json", type=Path)
    a = p.parse_args()
    if not PYTHON.exists():
        raise SystemExit("run `uv sync` in examples/two-agents first")
    with tempfile.TemporaryDirectory(prefix="agentrel-totals-") as d:
        found = asyncio.run(measure(Path(d), a.database, a.seconds))
    limits = {
        "mails": MAILS,
        "files": FILES,
        "files_in_the_crash": CRASH_FILES,
        "of_files": FOLDERS * EACH,
        "loop_s": LOOP_S,
    }
    out = {"machine": f"{platform.machine()}, {os.cpu_count()} cores", "limits": limits, **found}
    if a.json:
        a.json.write_text(json.dumps(out, indent=2) + "\n")
    wrong = [
        f"{way}: {what}"
        for way in ("folder", "database")
        for what, bad in (
            (
                "the loop was not stopped at the total",
                found[way]["with_totals"]["mail_loop"]["mails_sent"] != MAILS,
            ),
            (
                "not the files the total allows",
                found[way]["with_totals"]["tidying_up"]["files_deleted"] != FILES,
            ),
            ("a normal day was disturbed", found[way]["normal_day"] != {"mails_sent": 40, "told_done": 40}),
            ("a crash let more through", found[way]["crash"]["in_the_end"] > CRASH_FILES),
        )
        if bad
    ]
    raise SystemExit("; ".join(wrong) or 0)


if __name__ == "__main__":
    main()
