"""Two changes of one record, in every order in which things can happen. No model: the gateway of this
repository in this process, a shop that does what the order says, and a clock that is moved on.

The customer wants the address X. The answer to that is lost, so the customer asks for Y. X may arrive before
Y, after it, or never; the label is printed from a list that was made before; an older system writes the old
address back. What comes after the agent has heard about Y comes at once, or more than a minute later, when
the gateway has stopped waiting for X (`settle_s`). For each order: what the agent hears about Y, what is
signed, and where the parcel goes.

    uv run python scripts/perf/change_orders.py [--no-second-look]
"""

import argparse
import asyncio
import json
import logging
import tempfile
import time
from collections import Counter
from collections.abc import Iterator
from itertools import permutations
from pathlib import Path
from typing import Any

import httpx
import yaml
from agentrel_gateway import ToolGateway, load_config
from agentrel_gateway.service import SAY_RECORD, say_record, write_signing_key
from agentrel_guardrails import receipts as rc

DAY = 86_400
AFTER = {  # what has to have happened before
    "X lands": ["X sent"],
    "Y sent": ["X sent"],
    "Y lands": ["Y sent"],
    "look": ["Y lands"],
    "print": ["list"],
}
ALWAYS = ["X sent", "Y sent", "Y lands", "look"]
WORLDS = {  # what happens besides
    "X never arrives": [],
    "X arrives at some time": ["X lands"],
    "the label is printed": ["list", "print"],
    "X arrives, and the label": ["X lands", "list", "print"],
    "the old system writes back": ["import"],
    "X arrives, and the old system": ["X lands", "import"],
}
moved = [0.0]
real = time.time
time.time = lambda: real() + moved[0]


def orders(more: list[str]) -> Iterator[tuple[str, ...]]:
    for order in permutations(ALWAYS + more):
        at = {e: i for i, e in enumerate(order)}
        if all(at[b] < at[e] for e, before in AFTER.items() if e in at for b in before):
            yield order


class Shop(httpx.AsyncBaseTransport):
    def __init__(self) -> None:
        self.address, self.listed, self.label = "old", "old", None
        self.may_land, self.landed, self.may_look = asyncio.Event(), asyncio.Event(), asyncio.Event()

    @property
    def goes_to(self) -> str:
        return self.label or self.address

    def write(self, address: str) -> None:
        if self.label is None:
            self.address = address

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            await self.may_look.wait()
            printed = self.label is not None
            return httpx.Response(200, json={"id": "S-1", "address": self.goes_to, "label_printed": printed})
        if json.loads(await request.aread())["address"] == "X":
            raise httpx.ReadTimeout("lost")
        await self.may_land.wait()
        self.write("Y")
        self.landed.set()
        return httpx.Response(200, json={})


def gateway(folder: Path, shop: Shop, second_look: bool) -> ToolGateway:
    write_signing_key(folder / "key")
    tools = {"lookup": ["reads_private"], "change": ["changes_state"]}
    rules = {t: {"authentication": "none", "labels": labels} for t, labels in tools.items()}
    (folder / "policy.yaml").write_text(yaml.safe_dump({"id": "shop", "tools": rules}))
    status = {"field": "address", "done": ["{address}"]}
    status["failed_if"] = {"field": "label_printed", "one_of": ["true"]}
    look = {"tool": "lookup", "args": {"order": "order"}, "found": "id", "status": status, "decides": True}
    if second_look:
        look["look_again_s"] = DAY
    change = {"method": "POST", "body": "arguments", "reconcile": look}
    config = {
        "gateway_id": "shop-gw",
        "agent": "shop",
        "agents": [{"token": "env:AGENT", "credential_id": "a"}],
        "policy": "policy.yaml",
        "signing": {"key_id": "shop-gw/1", "key_file": "key"},
        "spool_dir": "spool",
        "upstreams": {"shop": {"url": "http://shop", "timeout_s": 5}},
        "tools": {
            "lookup": {"upstream": "shop", "path": "/lookup", "query": {"order": "order"}},
            "change": {"upstream": "shop", "path": "/change", **change},
        },
    }
    (folder / "gateway.yaml").write_text(yaml.safe_dump(config))
    return ToolGateway(load_config(folder / "gateway.yaml"), upstream_transport=shop)


async def play(order: tuple[str, ...], late: bool, second_look: bool) -> Counter[str]:
    shop = Shop()
    with tempfile.TemporaryDirectory() as folder:
        gw = gateway(Path(folder), shop, second_look)

        def ask(address: str) -> asyncio.Task[Any]:
            headers = {"Authorization": f"Bearer {KEY}", "X-Session-Id": "s"}
            return asyncio.create_task(gw.call("change", {"order": "O-1", "address": address}, headers))

        async def goes_by(seconds: float) -> None:
            moved[0] += seconds
            gw._looked.clear()
            await gw.reconcile()
            if second_look:
                await gw.look_again()

        y = None
        for event in order:
            if event == "X sent":
                await ask("X")
            elif event == "Y sent":
                y = ask("Y")
                await asyncio.sleep(0)
            elif event == "Y lands":
                shop.may_land.set()
                await shop.landed.wait()
            elif event == "look":
                shop.may_look.set()
                assert y is not None
                await y
                if late:
                    await goes_by(61)
            elif event in ("X lands", "import"):
                shop.write("X" if event == "X lands" else "old")
            elif event == "list":
                shop.listed = shop.address
            else:
                shop.label = shop.listed
        assert y is not None
        note = " ".join(y.result().headers.get("x-agentrel-note", "").split())
        heard = next((k for k in SAY_RECORD if say_record(k, "lookup") == note), str(y.result().status))
        await goes_by(61)
        await goes_by(DAY + 1)
        public = {"shop-gw/1": gw.chain.key.public_key()}
        said = [rc.open_envelope(r.envelope, public).payload for r in gw.spool.pending(100)[0]]
    calls = {
        p["receipt_id"]: p["args_preview"]["address"]
        for p in said
        if p.get("tool") == "change" and "act" in p
    }
    signed = {(calls[p["reconciles"]], p["outcome"]) for p in said if p.get("kind") == "reconcile"}
    gets_y, told = shop.goes_to == "Y", heard == "committed"
    done = ("Y", "committed") in signed
    return Counter(
        {
            "orders": 1,
            "told done": told,
            "told done, goes elsewhere": told and not gets_y,
            "signed done, goes elsewhere": done and not gets_y,
            "and nobody hears of it": done and not gets_y and ("Y", "no_longer") not in signed,
            "alarm, and it goes to Y": gets_y and ("Y", "no_longer") in signed,
            "goes to Y, and heard less": gets_y and not told,
            "goes to Y, never signed": gets_y and not done,
        }
    )


KEY = "change-orders-agent-credential-0123456789"


async def main() -> None:
    import os

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-second-look", action="store_true")
    second_look = not parser.parse_args().no_second_look
    os.environ["AGENT"] = KEY
    logging.disable(logging.ERROR)
    total: dict[bool, Counter[str]] = {}
    for late in (False, True):
        total[late] = Counter()
        for more in WORLDS.values():
            for order in orders(more):
                total[late].update(await play(order, late, second_look))
    print(f"{'the rest comes':32}{'at once':>12}{'later':>12}")
    for what in total[False]:
        print(f"{what:32}{total[False][what]:>12}{total[True][what]:>12}")


if __name__ == "__main__":
    asyncio.run(main())
