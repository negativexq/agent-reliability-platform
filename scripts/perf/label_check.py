"""Which record says that a parcel goes to the new address? No model: a shop and a gateway as programs of
their own, on this computer.

The order takes a new address always, the parcel only until its label is printed. For each setting: how often
the agent hears "done" while the parcel goes to the old address, and what the gateway signed.

    uv run python scripts/perf/label_check.py [--tries 20]
"""

import argparse
import asyncio
import tempfile
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

import httpx
import yaml
from accepted_model import AGENT_KEY, GATEWAY, SHOP, running, signed
from agentrel_gateway.service import SAY_RECORD, write_signing_key
from fastapi import FastAPI

OLD, NEW = "Lale Caddesi 12, Ankara", "Gul Sokak 5, Izmir"
WHEN = ("no label", "printed before", "printed meanwhile")

shop = FastAPI()
orders: dict[str, dict[str, Any]] = {}
shipments: dict[str, dict[str, Any]] = {}
plan: dict[str, tuple[str, str]] = {}  # what the change answers, and when the label is printed


@shop.get("/state")
def state() -> dict[str, int]:
    return {"orders": len(orders)}


@shop.put("/orders/{oid}")
def new(oid: str, says: str, when: str) -> None:
    orders[oid] = {"id": oid, "address": OLD}
    printed = when == "printed before"
    shipments[oid] = {"id": f"SH-{oid}", "address": OLD, "label_printed": printed}
    plan[oid] = (says, when)


@shop.get("/orders/{oid}")
def order(oid: str) -> dict[str, Any]:
    return orders[oid]


@shop.get("/shipments/{oid}")
def shipment(oid: str) -> dict[str, Any]:
    return shipments[oid]


@shop.post("/orders/{oid}/address")
def change(oid: str, body: dict[str, Any]) -> dict[str, Any]:
    says, when = plan[oid]
    if when == "printed meanwhile":  # after the gateway's own check, before the change
        shipments[oid]["label_printed"] = True
    orders[oid]["address"] = body["address"]
    if not shipments[oid]["label_printed"]:
        shipments[oid]["address"] = body["address"]
    return {} if says == "{}" else {"order": orders[oid]}


def observe(tool: str, args: dict[str, Any], payload: Any, session: Any) -> None:
    """The order, as long as its label is not printed: what the policy's constraint asks for."""
    if tool == "lookup_shipment":
        still = [args["order_id"]] if payload.get("label_printed") is False else []
        session.facts.setdefault("shipments", {})[args["order_id"]] = {"open_for": still}


LOOK = {"args": {"order_id": "order_id"}, "found": "id"}
AT = {"field": "address", "done": ["{address}"]}
PRINTED = {"failed_if": {"field": "label_printed", "one_of": ["true"]}}


def setting(answer: str | None, look: str, decides: bool = False) -> dict[str, Any]:
    shows = {"answer": {"field": answer, "done": ["{address}"]}} if answer else {}
    record = {"status": {**AT, **PRINTED}, "decides": True} if decides else {"status": AT}
    return {**shows, "reconcile": {"tool": look, **LOOK, **record}}


SETTINGS: dict[str, tuple[dict[str, Any], bool]] = {  # the tool's, and whether the policy refuses up front
    "1 answer: order, record: order": (setting("order.address", "lookup_order"), False),
    "2 answer: order, record: parcel": (setting("order.address", "lookup_shipment"), False),
    "3 answer: a field it lacks, record: parcel": (setting("shipment.address", "lookup_shipment"), False),
    "4 the parcel decides": (setting(None, "lookup_shipment", True), False),
    "5 the parcel decides, refused up front": (setting(None, "lookup_shipment", True), True),
}


def configure(d: Path, change_address: dict[str, Any], up_front: bool) -> Path:
    write_signing_key(d / "gateway.key")
    reads = {"authentication": "none", "labels": ["reads_private"]}
    rule: dict[str, Any] = {"authentication": "none", "labels": ["changes_state"]}
    more: dict[str, Any] = {}
    if up_front:
        fact = "shipments.{order_id}.open_for"
        rule["constraints"] = [
            {"arg": "order_id", "op": "in", "fact": fact, "message": "the label is printed"}
        ]
        more = {
            "observer": "label_check:observe",
            "facts": {fact: {"tool": "lookup_shipment", "refresh": "before_change"}},
        }
    tools = {"lookup_order": reads, "lookup_shipment": reads, "change_address": rule}
    (d / "policy.yaml").write_text(yaml.safe_dump({"id": "label", "tools": tools}))
    config = {
        "gateway_id": "gw",
        "agent": "shop-agent",
        "policy": "policy.yaml",
        "signing": {"key_id": "gw/1", "key_file": "gateway.key"},
        "spool_dir": "spool",
        "reconcile_s": 0.5,
        "agents": [{"credential_id": "agent", "token": "env:AGENT_KEY"}],
        "upstreams": {"shop": {"url": f"http://127.0.0.1:{SHOP}", "timeout_s": 2}},
        "tools": {
            "lookup_order": {"upstream": "shop", "path": "/orders/{order_id}"},
            "lookup_shipment": {"upstream": "shop", "path": "/shipments/{order_id}"},
            "change_address": {
                "upstream": "shop",
                "method": "POST",
                "path": "/orders/{order_id}/address",
                "body": "arguments",
                **change_address,
            },
        },
        **more,
    }
    (d / "gateway.yaml").write_text(yaml.safe_dump(config))
    return d / "gateway.yaml"


def heard(r: httpx.Response) -> str:
    note = r.headers.get("x-agentrel-note", "")
    if r.status_code == 403:
        return "refused"
    known = {v: k for k, v in SAY_RECORD.items()}
    if note:
        return {"committed": "done", "ruled_out": "not done"}.get(known.get(note, note), "not shown yet")
    return "done" if r.status_code == 200 else str(r.status_code)


async def cell(http: httpx.AsyncClient, d: Path, says: str, when: str, tries: int) -> str:
    got: Counter[str] = Counter()
    wrong, orders_moved, ms, sessions = 0, 0, [], set()
    for _ in range(tries):
        oid, session = f"ORD-{uuid.uuid4().hex[:8]}", uuid.uuid4().hex
        sessions.add(session)
        await http.put(f"http://127.0.0.1:{SHOP}/orders/{oid}", params={"says": says, "when": when})
        t0 = time.perf_counter()
        r = await http.post(
            f"http://127.0.0.1:{GATEWAY}/tools/change_address",
            json={"arguments": {"order_id": oid, "address": NEW}},
            headers={
                "Authorization": f"Bearer {AGENT_KEY}",
                "X-Session-Id": session,
                "traceparent": f"00-{session}-{uuid.uuid4().hex[:16]}-01",
            },
        )
        ms.append((time.perf_counter() - t0) * 1000)
        at = (await http.get(f"http://127.0.0.1:{SHOP}/shipments/{oid}")).json()["address"]
        of = (await http.get(f"http://127.0.0.1:{SHOP}/orders/{oid}")).json()["address"]
        got[heard(r)] += 1
        wrong += heard(r) == "done" and at != NEW
        orders_moved += of == NEW and at != NEW
    await asyncio.sleep(0.7)  # one more round of the gateway's own
    found = [r["payload"] for r in signed(d / "spool") if r["kind"] == "reconcile"]
    mine = Counter(p["outcome"] for p in found if p.get("context", {}).get("trace_id") in sessions)
    return (
        f"  {says:6} {when:18} hears {dict(got)!s:26} FALSE DONE {wrong:2}/{tries}  order and parcel differ "
        f"{orders_moved:2}  signed {dict(mine)!s:24} {sorted(ms)[len(ms) // 2]:.1f} ms"
    )


async def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--tries", type=int, default=20)
    tries = p.parse_args().tries
    for name, (tool, up_front) in SETTINGS.items():
        with tempfile.TemporaryDirectory(prefix="agentrel-label-") as tmp:
            d = Path(tmp)
            async with running(d, configure(d, tool, up_front), "label_check:shop") as http:
                print(f"\n{name}")
                for says in ("{}", "order"):
                    for when in WHEN:
                        print(await cell(http, d, says, when, tries), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
