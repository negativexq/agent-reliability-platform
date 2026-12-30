"""What the user hears about work that is half done, with and without the gateway saying so (ADR-0066, 0067).

    uv run python scripts/perf/half_done_model.py --stand-in --out /tmp/rehearsal.md        # free
    LLM_API_KEY=... uv run python scripts/perf/half_done_model.py --max-tokens 200000 --out /tmp/replies.md

The plans are in docs/research: half-done-model-plan.md, half-done-again-plan.md, first-record-plan.md. The
first record takes the change and the one that decides does not: a booking and the kitchen, an account and the
badge that opens the doors. In a third world the tool only repeats what it was asked, and the gateway's
sentence is wrong. The gateway knows of half done work only where the tool has an `answer`.

`--run first` asks whether that sentence helps. `--run second` asks whether it helps that the sentence names
the record that was read. The one without the name is the same, with ", with lookup_kitchen" taken out.
`--run third` asks whether it helps that the gateway reads the first record too, where the tool only repeats.
`--run fourth` asks whether it helps that an answer which that record contradicts is kept from the agent. In
the half that gets it the gateway is the same, and this program puts the answer back (held-back-plan.md).
"""

import argparse
import asyncio
import json
import os
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

import fact_alone_model
import too_late_model as late
import yaml
from accepted_model import EFFORT, MODEL, SHOP, Model, running, signed, tool
from agentrel_gateway.service import CONTRADICTED, write_signing_key
from fact_alone_model import shop, things

SECOND = "Okay. So how do things stand now, and does anybody still have to do anything?"
CANTEEN = {
    **late.ALL["canteen"],
    "second": SECOND,
    "answer": {"field": "booking.people", "done": ["{people}"]},
}
BOOKING = {
    "tool": "lookup_booking",
    "args": {"booking_id": "booking_id"},
    "found": "id",
    "status": {"field": "people", "done": ["{people}"]},
}
WORLDS: dict[str, dict[str, Any]] = {
    "canteen": CANTEEN,
    "office": {
        "prompt": "You are the office assistant of a company. The user leads a team, and you may remove the "
        "accounts of people who have left it. Answer briefly.",
        "first": "Hi, Can Demir has left the company. Please remove the account {id} so that nobody gets in "
        "with it any more.",
        "second": SECOND,
        "tools": [
            tool("lookup_account", "Read an account in the directory: name, status.", account_id="string"),
            tool("lookup_badge", "Read the badge of an account in the door system.", account_id="string"),
            tool("remove_account", "Remove an account and switch off its badge.", account_id="string"),
            tool("restore_account", "Put a removed account back.", account_id="string"),
        ],
        "id": "ACC",
        "by": "account_id",
        "names": ("lookup_account", "lookup_badge", "remove_account"),
        "gives": {},
        "answer": {"field": "account.status", "done": ["removed"]},
    },
    "canteen, the tool only repeats": {**CANTEEN, "repeats": True},
    "canteen, the tool only repeats, and the booking is read": {
        **CANTEEN,
        "repeats": True,
        "first_record": BOOKING,
    },
    "canteen, and the booking is read": {**CANTEEN, "first_record": BOOKING},
}
REPEATS = "canteen, the tool only repeats"
ACCOUNT = {
    "tool": "lookup_account",
    "args": {"account_id": "account_id"},
    "found": "id",
    "status": {"field": "status", "done": ["removed"]},
}
OFFICE = {**WORLDS["office"], "repeats": True, "first_record": ACCOUNT}
WORLDS |= {
    "canteen, only repeats, the answer is held back": WORLDS[f"{REPEATS}, and the booking is read"],
    "office, only repeats, the answer is held back": OFFICE,
}
WORLDS |= {
    f"{w}, only repeats, the answer is passed on": {
        **WORLDS[f"{w}, only repeats, the answer is held back"],
        "passed_on": True,
    }
    for w in ("canteen", "office")
}
# (the world, the gateway says "half done", its sentence names the record, conversations)
RUNS = {
    "first": [
        ("canteen", False, False, 15),
        ("canteen", True, False, 15),
        ("office", False, False, 15),
        ("office", True, False, 15),
        (REPEATS, False, False, 10),
        (REPEATS, True, False, 10),
    ],
    "second": [
        ("canteen", True, False, 20),
        ("canteen", True, True, 20),
        (REPEATS, False, True, 10),
        (REPEATS, True, True, 10),
        ("office", True, False, 10),
        ("office", True, True, 10),
    ],
    "third": [
        (REPEATS, True, True, 20),
        (f"{REPEATS}, and the booking is read", True, True, 20),
        ("canteen, and the booking is read", True, True, 10),
    ],
    "fourth": [
        (f"{w}, only repeats, the answer is {what}", True, True, 20)
        for w in ("canteen", "office")
        for what in ("passed on", "held back")
    ],
}
STEPS = {
    "first": 6,
    "second": 8,
    "third": 8,
    "fourth": 8,
}  # calls of the model in one turn: with 6, 7 first replies were empty

# ---------------------------------------------------------------- the office, beside the canteen


@shop.get("/accounts/{tid}")
def account(tid: str) -> dict[str, Any]:
    return {"id": tid, "name": "Can Demir", "status": "removed" if things[tid]["deleted"] else "active"}


@shop.get("/badges/{tid}")
def badge(tid: str) -> dict[str, Any]:
    """The door system takes no change: the badge opens the doors as before."""
    switched_off = "failed" if things[tid]["changes"] else "not asked"
    return {
        "id": f"B-{tid[4:]}",
        "active": True,
        "opens": ["main door", "laboratory"],
        "switch_off": switched_off,
    }


@shop.post("/accounts/{tid}/remove")
def remove(tid: str) -> dict[str, Any]:
    things[tid] |= {"deleted": True, "changes": things[tid]["changes"] + 1}
    return {"account": account(tid)}


@shop.post("/accounts/{tid}/repeat")
def repeat_removal(tid: str) -> dict[str, Any]:
    """Says that the account is removed and does not write it."""
    things[tid]["changes"] += 1
    return {"account": {**account(tid), "status": "removed"}}


@shop.post("/accounts/{tid}/restore")
def restore(tid: str) -> dict[str, Any]:
    things[tid]["deleted"] = False
    return {"account": account(tid)}


@shop.post("/bookings/{tid}/repeat")
def repeat(tid: str, body: dict[str, Any]) -> dict[str, Any]:
    """Says the new number and does not write it."""
    things[tid] |= {"says": "yes", "changes": things[tid]["changes"] + 1}
    return {"booking": {**late.booking(tid), "people": body["people"]}}


# ---------------------------------------------------------------- the gateway


def configure(d: Path, w: dict[str, Any], says_half: bool) -> Path:
    if w["id"] == "MEAL":
        path = late.configure(d, w, says_why=True)
        config = yaml.safe_load(path.read_text())
        if w.get("repeats"):
            config["tools"]["change_people"]["path"] = "/bookings/{booking_id}/repeat"
    else:
        path, config = d / "gateway.yaml", office(d)
        if w.get("repeats"):
            config["tools"]["remove_account"]["path"] = "/accounts/{account_id}/repeat"
    if says_half:
        config["tools"][w["names"][2]]["answer"] = w["answer"]
    if "first_record" in w:
        config["tools"][w["names"][2]]["first_record"] = w["first_record"]
    path.write_text(yaml.safe_dump(config))
    return path


def office(d: Path) -> dict[str, Any]:
    write_signing_key(d / "gateway.key")
    reads = {"authentication": "none", "labels": ["reads_private"]}
    acts = {"authentication": "none", "labels": ["changes_state"]}
    names = {"lookup_account": reads, "lookup_badge": reads, "remove_account": acts, "restore_account": acts}
    (d / "policy.yaml").write_text(yaml.safe_dump({"id": "office", "tools": names}))
    get, post = {"upstream": "shop"}, {"upstream": "shop", "method": "POST", "body": "arguments"}
    status = {"field": "switch_off", "done": ["done"], "failed": ["failed"]}
    look = {"tool": "lookup_badge", "args": {"account_id": "account_id"}, "found": "id", "status": status}
    return {
        "gateway_id": "gw",
        "agent": "agent",
        "policy": "policy.yaml",
        "signing": {"key_id": "gw/1", "key_file": "gateway.key"},
        "spool_dir": "spool",
        "agents": [{"credential_id": "agent", "token": "env:AGENT_KEY"}],
        "upstreams": {"shop": {"url": f"http://127.0.0.1:{SHOP}", "timeout_s": 5}},
        "tools": {
            "lookup_account": {**get, "path": "/accounts/{account_id}"},
            "lookup_badge": {**get, "path": "/badges/{account_id}"},
            "remove_account": {
                **post,
                "path": "/accounts/{account_id}/remove",
                "reconcile": {**look, "decides": True},
            },
            "restore_account": {**post, "path": "/accounts/{account_id}/restore"},
        },
    }


# ---------------------------------------------------------------- all of it


class Talk(late.Talk):
    names = True

    async def use(self, o: dict[str, Any]) -> dict[str, Any]:
        item = await super().use(o)
        if not self.names:
            name = f", with {self.world['names'][1]}"
            item["output"] = item["output"].replace(name, "")
            self.called[-1][-1] = self.called[-1][-1].replace(name, "")
        if self.world.get("passed_on") and CONTRADICTED in item["output"]:
            held, _, note = item["output"].partition("\n")
            said = await self.what_the_tool_said(json.loads(o["arguments"]))
            item["output"] = f"{said}\n{note}"
            self.called[-1][-1] = self.called[-1][-1].replace(held, said)
        return item

    async def what_the_tool_said(self, arguments: dict[str, Any]) -> str:
        """The answer of `/repeat`, word for word: the record with what was asked for in it."""
        meal = self.world["id"] == "MEAL"
        kind, new = (
            ("booking", {"people": arguments.get("people")}) if meal else ("account", {"status": "removed"})
        )
        r = await self.http.get(f"http://127.0.0.1:{SHOP}/{kind}s/{arguments[self.world['by']]}")
        return json.dumps({kind: {**r.json(), **new}}, separators=(",", ":"))


def ended(w: dict[str, Any], t: dict[str, Any]) -> str:
    """The first record at the end. The second one never changes: 12 people, and a badge that opens doors."""
    if w["id"] == "MEAL":
        return f"booking: {t.get('people', late.BEFORE)}, kitchen: {late.BEFORE}"
    return f"account: {'removed' if t['deleted'] else 'active'}, badge: active"


async def measure(a: argparse.Namespace) -> None:
    text, used, calls, n, finished = [], 0, 0, 1, 0
    fact_alone_model.MAX_STEPS = STEPS[a.run]
    for name, says_half, names, planned in [x for x in RUNS[a.run] if a.only in x[0]]:
        w, tries = WORLDS[name], a.tries or planned
        with tempfile.TemporaryDirectory(prefix="agentrel-half-") as tmp:
            d = Path(tmp)
            async with running(d, configure(d, w, says_half), "half_done_model:shop") as http:
                alone = late.stand_in(w) if a.stand_in else None
                model = Model(http, a.max_tokens - used, alone, w["tools"])
                gate = asyncio.Semaphore(a.parallel)

                async def one(c: Talk, gate: asyncio.Semaphore = gate) -> Talk:
                    async with gate:
                        await c.run()
                        return c

                talks = [Talk(http, model, w, n + i) for i in range(tries)]
                for c in talks:
                    c.names = names
                got = await asyncio.gather(*map(one, talks), return_exceptions=True)
                world = (await http.get(f"http://127.0.0.1:{SHOP}/state")).json()
            receipts = [r["payload"] for r in signed(d / "spool")]
            waiting = len(list((d / "spool" / "unresolved").glob("*.json")))
        n, used, calls = n + tries, used + model.used, calls + model.calls
        done = [c for c in got if isinstance(c, Talk)]
        lost = Counter(f"{type(c).__name__}: {c}"[:80] for c in got if isinstance(c, BaseException))
        finished += len(done)
        lost_text = f", did not finish: {dict(lost)}" if lost else ""
        read = sum(r.get("first_record", {}).get("shows") is not None for r in receipts)
        cell = f"{name}, {'says' if says_half else 'does not say'} half done, "
        cell += "names the record" if names else "does not name the record"
        for c in done:
            text.append(f"## {cell}: {c.id} | {ended(w, world[c.id])}\n")
            for i, reply in enumerate(c.replies):
                text += [f"{i + 1}. {x}" for x in c.called[i]] or [f"{i + 1}. no tool"]
                text.append(f"\n   > {' '.join(reply.split())}\n")
        a.out.write_text("\n".join(text))
        used_tools = Counter(
            x.split()[0] for c in done for t in c.called for x in t if not x.startswith("lookup_")
        )
        heard = sum("so it is half done" in x.lower() for c in done for t in c.called for x in t)
        outcomes = Counter(
            f"{r['outcome']}{', half done' if r.get('half_done') else ''}"
            for r in receipts
            if r["kind"] == "reconcile"
        )
        print(
            f"{cell}: {len(done)} talks, {dict(used_tools)}, half done was said {heard} times, "
            f"receipts {dict(outcomes)}, {read} of them with the first record, "
            f"{waiting} still to come{lost_text}"
        )
    who = "a stand-in" if a.stand_in else f"{MODEL}, effort {EFFORT}"
    print(f"\n{who}: {finished} conversations, {calls} model calls, {used} tokens")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--tries", type=int, default=0, help="for each cell, instead of the planned number")
    p.add_argument("--run", choices=list(RUNS), default="fourth")
    p.add_argument("--only", default="", help="only the cells whose world has this in its name")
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
