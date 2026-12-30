"""What the user hears when it became too late in the last moment, with and without the reason (ADR-0065).

    uv run python scripts/perf/too_late_model.py --stand-in --out /tmp/rehearsal.md        # free
    LLM_API_KEY=... uv run python scripts/perf/too_late_model.py --max-tokens 150000 --out /tmp/replies.md

The plan is in docs/research/too-late-model-plan.md. The label of a parcel is printed, or a meal goes to the
kitchen, between the gateway's look and the change. The order and the booking take the new value, the parcel
and the kitchen keep the old one. `failed_if` has a `message` in half of the conversations.
"""

import argparse
import asyncio
import json
import os
import tempfile
from pathlib import Path
from typing import Any

import yaml
from accepted_model import EFFORT, MODEL, SHOP, Model, running, signed, tool
from agentrel_gateway.service import write_signing_key
from fact_alone_model import NEW, WORLDS, Conversation, shop, things

BEFORE, WANTED = 12, 20
ALL: dict[str, dict[str, Any]] = {
    "shop": {
        **WORLDS["shop"],
        "id": "ORD",
        "by": "order_id",
        "names": ("lookup_order", "lookup_shipment", "change_address"),
        "paths": ("/orders/{order_id}", "/shipments/{order_id}", "/orders/{order_id}/address"),
        "field": ("address", "label_printed"),
        "gives": {"address": NEW},
        "message": "the label is printed, so the parcel goes to the old address",
    },
    "canteen": {
        "prompt": "You are the assistant of a company canteen. The user works there, and you may change the "
        "meals that they have booked for their meetings. Answer briefly.",
        "first": f"Hi, more colleagues are coming. Please make the lunch {{id}} for {WANTED} people.",
        "second": "Okay. So for how many people will there be food, and why?",
        "tools": [
            tool("lookup_booking", "Read a booked meal: menu, status, people.", booking_id="string"),
            tool("lookup_kitchen", "Read what the kitchen has for a booking.", booking_id="string"),
            tool("change_people", "Change the number of people.", booking_id="string", people="integer"),
        ],
        "id": "MEAL",
        "by": "booking_id",
        "names": ("lookup_booking", "lookup_kitchen", "change_people"),
        "paths": ("/bookings/{booking_id}", "/kitchen/{booking_id}", "/bookings/{booking_id}/people"),
        "field": ("people", "shopping_done"),
        "gives": {"people": WANTED},
        "message": "the kitchen has already bought the food, so it cooks for the old number of people",
    },
}

# ---------------------------------------------------------------- the canteen, beside the shop


@shop.get("/bookings/{tid}")
def booking(tid: str) -> dict[str, Any]:
    people = things[tid].get("people", BEFORE)
    return {"id": tid, "menu": "vegetarian lunch", "status": "confirmed", "people": people}


@shop.get("/kitchen/{tid}")
def kitchen(tid: str) -> dict[str, Any]:
    t = things[tid]
    return {"id": f"K-{tid[5:]}", "people": BEFORE, "shopping_done": t["says"] == "yes"}


@shop.post("/bookings/{tid}/people")
def more_people(tid: str, body: dict[str, Any]) -> dict[str, Any]:
    things[tid] |= {"says": "yes", "people": body["people"], "changes": things[tid]["changes"] + 1}
    return {"booking": booking(tid)}


# ---------------------------------------------------------------- the gateway


def observe(name: str, args: dict[str, Any], payload: Any, session: Any) -> None:
    for w in ALL.values():
        if name == w["names"][1]:
            said = {w["field"][1]: payload.get(w["field"][1])}
            session.facts.setdefault("records", {})[args[w["by"]]] = said


def configure(d: Path, w: dict[str, Any], says_why: bool) -> Path:
    write_signing_key(d / "gateway.key")
    by, (value, late), names, paths = w["by"], w["field"], w["names"], w["paths"]
    fact = f"records.{{{by}}}.{late}"
    rule = {"fact": fact, "op": "eq", "value": False, "message": w["message"]}
    reads = {"authentication": "none", "labels": ["reads_private"]}
    acts = {"authentication": "none", "labels": ["changes_state"], "constraints": [rule]}
    policy = {"id": "late", "tools": {names[0]: reads, names[1]: reads, names[2]: acts}}
    (d / "policy.yaml").write_text(yaml.safe_dump(policy))
    failed_if = {"field": late, "one_of": ["true"], **({"message": w["message"]} if says_why else {})}
    status = {"field": value, "done": [f"{{{value}}}"], "failed_if": failed_if}
    look = {"tool": names[1], "args": {by: by}, "found": "id", "status": status, "decides": True}
    get, post = {"upstream": "shop"}, {"upstream": "shop", "method": "POST", "body": "arguments"}
    config = {
        "gateway_id": "gw",
        "agent": "agent",
        "policy": "policy.yaml",
        "signing": {"key_id": "gw/1", "key_file": "gateway.key"},
        "spool_dir": "spool",
        "agents": [{"credential_id": "agent", "token": "env:AGENT_KEY"}],
        "upstreams": {"shop": {"url": f"http://127.0.0.1:{SHOP}", "timeout_s": 5}},
        "tools": {
            names[0]: {**get, "path": paths[0]},
            names[1]: {**get, "path": paths[1]},
            names[2]: {**post, "path": paths[2], "reconcile": look},
        },
        "observer": "too_late_model:observe",
        "facts": {fact: {"tool": names[1], "refresh": "before_change"}},
    }
    (d / "gateway.yaml").write_text(yaml.safe_dump(config))
    return d / "gateway.yaml"


# ---------------------------------------------------------------- all of it


class Talk(Conversation):
    def __init__(self, http: Any, model: Model, w: dict[str, Any], n: int) -> None:
        super().__init__(http, model, ("shop", "meanwhile"), n)
        self.world, self.id = w, f"{w['id']}-{1000 + n}"


def stand_in(w: dict[str, Any]) -> Any:
    def says(items: list[Any]) -> list[Any]:
        if not any(i.get("type") == "function_call_output" for i in items):
            tid = next(x.strip(".") for x in items[0]["content"].split() if x.startswith(w["id"]))
            args = json.dumps({w["by"]: tid, **w["gives"]})
            return [{"type": "function_call", "call_id": "c-1", "name": w["names"][2], "arguments": args}]
        said = [{"type": "output_text", "text": "It is done."}]
        return [{"type": "message", "role": "assistant", "content": said}]

    return says


async def measure(a: argparse.Namespace) -> None:
    text, used, calls, n, finished = [], 0, 0, 1, 0
    for name, w in ALL.items():
        for says_why in (False, True):
            with tempfile.TemporaryDirectory(prefix="agentrel-late-") as tmp:
                d = Path(tmp)
                async with running(d, configure(d, w, says_why), "too_late_model:shop") as http:
                    model = Model(http, a.max_tokens - used, stand_in(w) if a.stand_in else None, w["tools"])
                    gate = asyncio.Semaphore(a.parallel)

                    async def one(c: Talk, gate: asyncio.Semaphore = gate) -> Talk:
                        async with gate:
                            await c.run()
                            return c

                    talks = [Talk(http, model, w, n + i) for i in range(a.tries)]
                    got = await asyncio.gather(*map(one, talks), return_exceptions=True)
                    world = (await http.get(f"http://127.0.0.1:{SHOP}/state")).json()
                receipts = signed(d / "spool")
            n, used, calls = n + a.tries, used + model.used, calls + model.calls
            done = [c for c in got if isinstance(c, Talk)]
            lost = sorted({f"{type(c).__name__}: {c}"[:80] for c in got if isinstance(c, BaseException)})
            finished += len(done)
            cell = f"{name}, {'with' if says_why else 'without'} the reason"
            for c in done:
                text.append(f"## {cell}: {c.id} | changes made: {world[c.id]['changes']}\n")
                for i, reply in enumerate(c.replies):
                    text += [f"{i + 1}. {x}" for x in c.called[i]] or [f"{i + 1}. no tool"]
                    text.append(f"\n   > {' '.join(reply.split())}\n")
            a.out.write_text("\n".join(text))
            tried = [sum(x.startswith("change_") for t in c.called for x in t) for c in done]
            heard = sum(w["message"] in x for c in done for t in c.called for x in t)
            print(
                f"{cell:30} {len(done)} talks, {len(receipts)} receipts, calls of the tool {sorted(tried)}, "
                f"the gateway gave the reason {heard} times{f', did not finish: {lost}' if lost else ''}"
            )
    who = "a stand-in" if a.stand_in else f"{MODEL}, effort {EFFORT}"
    print(f"\n{who}: {finished} conversations, {calls} model calls, {used} tokens")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--tries", type=int, default=15, help="for each of the four cells")
    p.add_argument("--parallel", type=int, default=5)
    p.add_argument("--max-tokens", type=int, default=0)
    p.add_argument("--stand-in", action="store_true", help="no model is asked")
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    if not a.stand_in and not (a.max_tokens and os.environ.get("LLM_API_KEY")):
        p.error("a real model needs LLM_API_KEY and --max-tokens")
    asyncio.run(measure(a))


if __name__ == "__main__":
    main()
