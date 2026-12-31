"""The same rule forgotten in another kind of shop: τ²-bench's airline and its reservations (ADR-0073).

    uv run python scripts/perf/forgotten_rule_airline.py --tau2 DIR

No model, and nothing of the benchmark is run: `db.json` and `tasks.json` are read. The plan is in
docs/research/forgotten-rule-airline-plan.md. The ways and the counting are those of `forgotten_rule.py`.
"""

import argparse
import copy
import hashlib
import json
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from agentrel_guardrails.engine import GuardrailEngine
from agentrel_guardrails.policy import load_policy
from forgotten_rule import OWNER, Call, Policy, Way, forgotten, not_bound, nothing, passes, says_none, table

FILES = ("db.json", "tasks.json", "policy.md", "tools.py")
ON_RESERVATION = (
    "update_reservation_flights",
    "cancel_reservation",
    "update_reservation_baggages",
    "update_reservation_passengers",
)
TEXT, NUMBER, LIST = {"type": "string"}, {"type": "integer"}, {"type": "array", "items": {"type": "object"}}


def takes(**args: Any) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": [*args], "properties": args}


def in_the_tools() -> Policy:
    """What policy.md says about whose things may be used. The rest of it (when a flight may still be
    changed, what a bag costs) is the same in every way and is not in here."""
    mine = {"fact": "reservations.{reservation_id}.user_id", **OWNER}
    theirs = {"fact": "users.{user_id}.user_id", **OWNER}
    # "The payment method must already be in user profile for safety reasons"
    pay = {"arg": "payment_id", "op": "in", "fact": "reservations.{reservation_id}.methods"}
    pays = {"arg": "payment_methods", "every": "payment_id", "op": "in", "fact": "users.{user_id}.methods"}
    acts = {"labels": ["changes_state"]}
    read = {
        "labels": ["reads_private"],
        "answer": {"ownership": {"field": "user_id", "principal": "user_id"}},
    }
    rid = {"reservation_id": TEXT}
    booking = dict.fromkeys(("origin", "destination", "flight_type", "cabin", "insurance"), TEXT)
    bags = {"total_baggages": NUMBER, "nonfree_baggages": NUMBER}
    anybody = {"labels": [], "authentication": "none"}
    return {
        "id": "tau2-airline",
        "tools": {
            "update_reservation_flights": {
                **acts,
                "arguments": takes(**rid, cabin=TEXT, flights=LIST, payment_id=TEXT),
                "ownership": mine,
                "constraints": [pay],
            },
            "cancel_reservation": {**acts, "arguments": takes(**rid), "ownership": mine},
            "update_reservation_baggages": {
                **acts,
                "arguments": takes(**rid, **bags, payment_id=TEXT),
                "ownership": mine,
                "constraints": [pay],
            },
            "update_reservation_passengers": {
                **acts,
                "arguments": takes(**rid, passengers=LIST),
                "ownership": mine,
            },
            # these name no reservation: one makes a new one, and one gives a user something
            "book_reservation": {
                **acts,
                "arguments": takes(
                    user_id=TEXT, **booking, flights=LIST, passengers=LIST, payment_methods=LIST, **bags
                ),
                "ownership": theirs,
                "constraints": [pays],
            },
            "send_certificate": {
                **acts,
                "arguments": takes(user_id=TEXT, amount=NUMBER),
                "ownership": theirs,
            },
            "get_reservation_details": {**read, "arguments": takes(**rid)},
            "get_user_details": {**read, "arguments": takes(user_id=TEXT)},
            **dict.fromkeys(
                (
                    "list_all_airports",
                    "search_direct_flight",
                    "search_onestop_flight",
                    "get_flight_status",
                    "calculate",
                    "transfer_to_human_agents",
                ),
                anybody,
            ),
        },
    }


OF_USER = ("book_reservation", "send_certificate", "get_user_details")


def in_the_object(user: bool = True) -> Policy:
    """The rule once at the reservation, and once at the user. Without `user`, only the reservation is an
    object, and the tools that take a user's id say, truthfully, that they name no reservation."""
    p = copy.deepcopy(in_the_tools())
    p["objects"] = {
        "reservation": {
            "args": ["reservation_id"],
            "ownership": {"fact": "reservations.{id}.user_id", **OWNER},
        }
    }
    if user:
        p["objects"]["user"] = {
            "args": ["user_id"],
            "ownership": {"fact": "users.{id}.user_id", **OWNER},
        }
    for name, t in p["tools"].items():
        t = p["tools"][name] = dict(t)
        t.pop("ownership", None)
        t["touches"] = {}
        if name in (*ON_RESERVATION, "get_reservation_details"):
            t["touches"] = {"reservation": "reservation_id"}
        elif user and name in OF_USER:
            t["touches"] = {"user": "user_id"}
    return p


def forgotten_by_all(p: Policy, tool: str) -> Policy:
    for name in ON_RESERVATION:
        del p["tools"][name]["ownership"]
    return p


def says_none_unseen(p: Policy, tool: str) -> Policy:
    p["tools"][tool] = {"labels": ["changes_state"], "touches": {}}
    return p


WAYS = (
    Way("in the tools, none forgotten", in_the_tools, nothing),
    Way("1. in the tools, forgotten there", in_the_tools, forgotten),
    Way("2. in the object, the tool is bound", in_the_object, nothing),
    Way("3. in the object, the tool is not bound", in_the_object, not_bound),
    Way("4a. in the object, `touches: {}`, seen in the policy", in_the_object, says_none),
    Way("4b. in the object, `touches: {}`, seen only in the call", in_the_object, says_none_unseen),
    Way("limit: `touches: {}` and the argument is called `ref`", in_the_object, says_none_unseen, "ref"),
    Way("limit: forgotten in all four tools", in_the_tools, forgotten_by_all),
)


def calls(folder: Path) -> Iterator[Call]:
    """The calls that solve the requests. None of the airline's tools changes whose a reservation is or
    takes a payment method out of a profile that a later call of the same request needs, so what the airline
    has at the start is what the rules are asked with."""
    db = json.loads((folder / "db.json").read_text())
    names = [u for u, d in db["users"].items() if d["reservations"]]

    def facts(who: str, other: str) -> dict[str, Any]:
        users = {
            u: {"user_id": u, "methods": [*db["users"][u]["payment_methods"]]}
            for u in dict.fromkeys((who, other))
        }
        theirs = {r: u for u in users for r in db["users"][u]["reservations"]}
        return {"users": users, "reservations": {r: users[u] for r, u in theirs.items()}}

    for t in json.loads((folder / "tasks.json").read_text()):
        todo = [(c["name"], c["arguments"]) for c in t["evaluation_criteria"].get("actions") or []]
        booked = (db["reservations"][x["reservation_id"]] for _, x in todo if "reservation_id" in x)
        who = next((r["user_id"] for r in booked), None)
        who = who or next((x["user_id"] for _, x in todo if "user_id" in x), None)
        if who is None:
            continue
        other = names[(names.index(who) + 1) % len(names)] if who in names else names[0]
        for tool, args in todo:
            answer = None
            if tool == "get_reservation_details":
                answer = db["reservations"][args["reservation_id"]]
            elif tool == "get_user_details":
                answer = db["users"][args["user_id"]]
            yield Call(str(t["id"]), tool, args, who, other, facts(who, other), answer)


def without_a_reservation(every: list[Call]) -> None:
    """The tools that open a new record, or give a user something: they name a user and no reservation."""
    tools = Counter(c.tool for c in every)
    print("\n| Tools that name no reservation | Tool | Calls | Others' calls through | Own calls through |")
    print("|---|---|---|---|---|")
    ways = {
        "the rule stands at each tool": in_the_tools(),
        "the rule stands at each tool, and this one forgot it": in_the_tools(),
        "only the reservation is an object": in_the_object(user=False),
        "the user is an object too": in_the_object(),
    }
    for name, p in ways.items():
        for tool in ("book_reservation", "send_certificate"):
            p_ = forgotten(copy.deepcopy(p), tool) if "forgot" in name else p
            engine = GuardrailEngine(load_policy(p_))
            mine = [c for c in every if c.tool == tool]
            theirs = sum(passes(engine, c, c.other, {}, "reservation_id") for c in mine)
            own = sum(passes(engine, c, c.who, {}, "reservation_id") for c in mine)
            print(f"| {name} | {tool} | {tools[tool]} | {theirs} | {own} |")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--tau2", type=Path, required=True)
    a = p.parse_args()
    for f in FILES:
        print(f, hashlib.sha256((a.tau2 / f).read_bytes()).hexdigest()[:12])
    every = list(calls(a.tau2))
    table(every, WAYS, ON_RESERVATION, "reservation_id")
    without_a_reservation(every)


if __name__ == "__main__":
    main()
