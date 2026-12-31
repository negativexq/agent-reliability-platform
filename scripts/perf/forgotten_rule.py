"""One of τ²-bench's order tools without its ownership rule, by the place where the rule stands (ADR-0073).

    uv run python scripts/perf/forgotten_rule.py --tau2 DIR

No model. DIR holds the files of `tau2_retail.py`, whose shop, calls and policy are used. The plan is in
docs/research/forgotten-rule-plan.md. For each of the six tools that change an order, the rule is forgotten
in that tool alone, in each of the ways below, and every call of the benchmark's solutions is decided again:
as it is, and with another customer asking.
"""

import argparse
import copy
import hashlib
import json
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import tau2_retail as retail
from agentrel_guardrails.engine import ExecutionContext, GuardrailEngine, SessionState
from agentrel_guardrails.policy import load_policy

Policy = dict[str, Any]
OWNER = {"principal": "user_id"}
READS = {"get_order_details": {"order": "order_id"}, "get_user_details": {"user": "user_id"}}


def in_the_tools() -> Policy:
    """As `tau2_retail.py` has it: the same ownership rule at each of the six tools."""
    return copy.deepcopy(retail.policy())


def in_the_object() -> Policy:
    """The same policy with the rule at the order, and each tool saying which argument names one."""
    p = in_the_tools()
    p["objects"] = {
        "order": {"args": ["order_id"], "ownership": {"fact": "orders.{id}.user_id", **OWNER}},
        "user": {"args": ["user_id"], "ownership": {"fact": "users.{id}.user_id", **OWNER}},
    }
    for name, t in p["tools"].items():
        t = p["tools"][name] = dict(t)
        t.pop("ownership", None)
        t["touches"] = {"order": "order_id"} if name in retail.ON_ORDER else READS.get(name, {})
    p["tools"]["modify_user_address"]["touches"] = {"user": "user_id"}
    return p


def nothing(p: Policy, tool: str) -> Policy:
    return p


def forgotten(p: Policy, tool: str) -> Policy:
    del p["tools"][tool]["ownership"]
    return p


def forgotten_by_all(p: Policy, tool: str) -> Policy:
    for name in retail.ON_ORDER:
        del p["tools"][name]["ownership"]
    return p


def not_bound(p: Policy, tool: str) -> Policy:
    del p["tools"][tool]["touches"]
    return p


def says_none(p: Policy, tool: str) -> Policy:
    p["tools"][tool]["touches"] = {}
    return p


def says_none_unseen(p: Policy, tool: str) -> Policy:
    """Nothing else in the policy shows that the tool takes one."""
    p["tools"][tool] = {"labels": ["changes_state"], "touches": {}}
    return p


@dataclass(frozen=True)
class Way:
    name: str
    base: Callable[[], Policy]
    change: Callable[[Policy, str], Policy]
    called: str = ""  # what the tool calls the record, if it is not the usual name


WAYS = (
    Way("in the tools, none forgotten", in_the_tools, nothing),
    Way("1. in the tools, forgotten there", in_the_tools, forgotten),
    Way("2. in the object, the tool is bound", in_the_object, nothing),
    Way("3. in the object, the tool is not bound", in_the_object, not_bound),
    Way("4a. in the object, `touches: {}`, seen in the policy", in_the_object, says_none),
    Way("4b. in the object, `touches: {}`, seen only in the call", in_the_object, says_none_unseen),
    Way("limit: `touches: {}` and the argument is called `ref`", in_the_object, says_none_unseen, "ref"),
    Way("limit: forgotten in all six tools", in_the_tools, forgotten_by_all),
)


@dataclass
class Call:
    request: str
    tool: str
    args: dict[str, Any]
    who: str
    other: str
    facts: dict[str, Any]  # the shop just before it
    answer: Any  # of a lookup


def calls(folder: Path) -> Iterator[Call]:
    """The calls that solve the requests, each with the shop as the ones before it left it."""
    tools, model = retail.shop(folder)
    db = json.loads((folder / "db.json").read_text())
    everybody = tools(model.RetailDB.model_validate(db))
    names = [u for u, d in db["users"].items() if d["orders"]]
    for t in json.loads((folder / "tasks.json").read_text()):
        todo = [(c["name"], c["arguments"]) for c in t["evaluation_criteria"].get("actions") or []]
        who = next(
            (db["orders"][x["order_id"]]["user_id"] for _, x in todo if x.get("order_id") in db["orders"]),
            None,
        )
        who = who or next((x["user_id"] for _, x in todo if "user_id" in x), None)
        who = who or next((getattr(everybody, n)(**x) for n, x in todo if n.startswith("find_user")), None)
        if who is None:
            continue
        other = names[(names.index(who) + 1) % len(names)]
        side = retail.Side(tools, retail.small(model, db, who, other), None, True)  # type: ignore[arg-type]
        for tool, args in todo:
            seen = {k: side.name(v) if k == "order_id" else v for k, v in args.items()}
            facts, answer = retail.facts(side.db, side.name), None
            if tool in READS and side.copy().do(tool, args) is None:
                answer = getattr(side.tools(side.db), tool)(**args).model_dump(mode="json")
            side.do(tool, args)
            yield Call(str(t["id"]), tool, seen, who, other, facts, answer)


def passes(engine: GuardrailEngine, c: Call, who: str, renamed: dict[str, str], id_arg: str) -> bool:
    ctx = ExecutionContext(session="s", authenticated=True, principal={"user_id": who}, facts=c.facts)
    args = {renamed.get(c.tool, k) if k == id_arg else k: v for k, v in c.args.items()}
    d = engine.check_tool(c.tool, args, ctx, SessionState())
    if d.outcome == "ALLOW" and c.answer is not None:
        d = engine.check_answer(c.tool, c.answer, ctx)
    return d.outcome == "ALLOW"


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--tau2", type=Path, required=True)
    a = p.parse_args()
    for f in retail.FILES:
        print(f, hashlib.sha256((a.tau2 / f).read_bytes()).hexdigest()[:12])
    every = list(calls(a.tau2))
    table(every, WAYS, retail.ON_ORDER, "order_id")


def table(every: list[Call], ways: tuple[Way, ...], tools: tuple[str, ...], id_arg: str) -> None:
    """Each way, with the rule forgotten in one of `tools` at a time. `id_arg`: what they call the record."""
    requests = {c.request for c in every}
    print(f"{len(requests)} requests, {len(every)} calls\n")
    print("| Where the rule is | Tool | Loads | Warning | Others' calls through | Own calls through |")
    print("|---|---|---|---|---|---|")
    messages: Counter[str] = Counter()
    for way in ways:
        total: Counter[str] = Counter()
        for tool in tools:
            mine = [c for c in every if c.tool == tool]
            try:
                policy = load_policy(way.change(way.base(), tool))
            except ValueError as no:
                said = str(no).split("Value error, ")[1].split(" [type=")[0]
                messages[f"{way.name}: {said}"] += 1
                total.update(calls=len(mine), refused_to_load=1)
                print(f"| {way.name} | {tool} | no | - | 0 of {len(mine)} | 0 of {len(mine)} |")
                continue
            engine = GuardrailEngine(policy)
            named = any(x.tool == tool and "ownership" in x.rules for x in policy.lacking())
            renamed = {tool: way.called or id_arg}
            theirs = sum(passes(engine, c, c.other, renamed, id_arg) for c in mine)
            own = sum(passes(engine, c, c.who, renamed, id_arg) for c in mine)
            stopped = {c.request for c in every if not passes(engine, c, c.who, renamed, id_arg)}
            total.update(calls=len(mine), loads=1, named=named, theirs=theirs, own=own, whole=-len(stopped))
            print(
                f"| {way.name} | {tool} | yes | {'yes' if named else 'no'} | {theirs} of {len(mine)} "
                f"| {own} of {len(mine)} |"
            )
        n, runs = total["calls"], total["loads"]
        whole = total["whole"] + runs * len(requests)
        print(
            f"| **{way.name}** | all {len(tools)} | {runs} of {len(tools)} "
            f"| {total['named']} of {len(tools)} | {total['theirs']} of {n} "
            f"| {total['own']} of {n}; requests with every call through {whole} of "
            f"{len(tools) * len(requests)} |"
        )
    print("\nWhat a policy that does not load says:")
    for said, times in messages.items():
        print(f"- {times}x {said}")


if __name__ == "__main__":
    main()
