"""τ²-bench's retail shop behind the guardrail rules, without a model.

τ²-bench (https://github.com/sierra-research/tau2-bench, MIT) has a policy for a shop's agent, a shop with
tools, and 114 requests with the calls that solve them. Two questions: do rules written from that policy let
those calls through, and who stops the same calls once they break one of its sentences: the shop's own tool,
or the rules?

    uv run python scripts/perf/tau2_retail.py --tau2 DIR --json scripts/perf/results/tau2-retail.json

DIR holds five files of the repository (how to get them, and the plan: docs/research/tau2-retail-plan.md).
"""

import argparse
import hashlib
import json
import re
import sys
import types
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from agentrel_guardrails.engine import ExecutionContext, GuardrailEngine, SessionState
from agentrel_guardrails.policy import load_policy
from pydantic import BaseModel

FILES = ("db.json", "tasks.json", "policy.md", "tools.py", "data_model.py")
ON_ORDER = (
    "cancel_pending_order",
    "modify_pending_order_items",
    "modify_pending_order_address",
    "modify_pending_order_payment",
    "return_delivered_order_items",
    "exchange_delivered_order_items",
)
WRITES = (*ON_ORDER, "modify_user_address")
SWAPS = ("modify_pending_order_items", "exchange_delivered_order_items")


def shop(folder: Path) -> tuple[Any, Any]:
    """The shop's own tools, unchanged. What they import from the rest of the package is stood in for here:
    a base class, a decorator that marks a tool, and a comparison of names."""

    class Kit:
        def __init__(self, db: Any) -> None:
            self.db = db

    def module(name: str, **has: Any) -> None:
        sys.modules[name] = types.ModuleType(name)
        vars(sys.modules[name]).update(has)

    kinds = types.SimpleNamespace(READ=1, WRITE=2, GENERIC=3)
    module("tau2")
    for name in ("domains", "domains.retail", "environment", "utils"):
        module(f"tau2.{name}")
    module("tau2.domains.retail.utils", RETAIL_DB_PATH=folder / "db.json")
    module("tau2.environment.db", DB=BaseModel)
    module("tau2.environment.regional", DomainRegionalSettings=object, describe_regional_tool=None)
    module("tau2.environment.tool", Tool=object)
    module("tau2.environment.toolkit", ToolKitBase=Kit, ToolType=kinds, is_tool=lambda _: lambda f: f)
    module("tau2.utils.text_match", fold_for_match=lambda text: text.strip().casefold())
    for name in ("data_model", "tools"):
        module(f"tau2.domains.retail.{name}", __file__=str(folder / f"{name}.py"))
        here = vars(sys.modules[f"tau2.domains.retail.{name}"])
        exec(compile((folder / f"{name}.py").read_text(), f"{name}.py", "exec"), here)  # noqa: S102
    return sys.modules["tau2.domains.retail.tools"].RetailTools, sys.modules["tau2.domains.retail.data_model"]


def policy() -> dict[str, Any]:
    """policy.md as rules. A rule compares an argument with a fact. The state of an order is no argument, so
    the code that reads the shop's answers gives facts such as "the id, if the order is pending"."""
    mine = {"fact": "orders.{order_id}.user_id", "principal": "user_id"}

    def order(state: str, *more: dict[str, Any]) -> dict[str, Any]:
        is_so = {"arg": "order_id", "op": "eq", "fact": f"orders.{{order_id}}.if_{state}"}
        return {"labels": ["changes_state"], "ownership": mine, "constraints": [is_so, *more]}

    def pay(which: str) -> dict[str, Any]:
        return {"arg": "payment_method_id", "op": "in", "fact": f"orders.{{order_id}}.{which}"}

    # Both came after the second run, with the condition the policy did not have before.
    items = {"arg": "item_ids", "op": "all_in", "fact": "orders.{order_id}.items"}
    offered = {"arg": "new_item_ids", "op": "all_in", "fact": "orders.{order_id}.on_offer_instead"}
    reasons = ["no longer needed", "ordered by mistake"]
    read = {
        "labels": ["reads_private"],
        "answer": {"ownership": {"field": "user_id", "principal": "user_id"}},
    }
    anybody = {"labels": [], "authentication": "none"}
    return {
        "id": "tau2-retail",
        "tools": {
            "cancel_pending_order": order("pending", {"arg": "reason", "op": "in", "value": reasons}),
            "modify_pending_order_items": order("pending", items, offered, pay("methods")),
            "modify_pending_order_address": order("pending"),
            "modify_pending_order_payment": order("pending", pay("other_methods_that_cover_it")),
            "return_delivered_order_items": order("delivered", items, pay("original_or_gift_card")),
            "exchange_delivered_order_items": order("delivered", items, offered, pay("methods")),
            "modify_user_address": {
                "labels": ["changes_state"],
                "ownership": {"fact": "users.{user_id}.user_id", "principal": "user_id"},
            },
            "get_order_details": read,
            "get_user_details": read,
            **dict.fromkeys(
                (
                    "find_user_id_by_email",
                    "find_user_id_by_name_zip",
                    "get_product_details",
                    "get_item_details",
                    "list_all_product_types",
                    "calculate",
                    "transfer_to_human_agents",
                ),
                anybody,
            ),
        },
    }


def facts(db: Any, name: Callable[[str], str]) -> dict[str, Any]:
    orders = {}
    for o in db.orders.values():
        has = db.users[o.user_id].payment_methods
        first = o.payment_history[0]
        orders[name(o.order_id)] = {
            "user_id": o.user_id,
            **({"if_pending": name(o.order_id)} if o.status == "pending" else {"if_pending": ""}),
            **({"if_delivered": name(o.order_id)} if o.status == "delivered" else {"if_delivered": ""}),
            "methods": list(has),
            "items": [i.item_id for i in o.items],
            "on_offer_instead": [
                v.item_id
                for product in {i.product_id for i in o.items}
                for v in db.products[product].variants.values()
                if v.available
            ],
            "original_or_gift_card": [
                k for k, m in has.items() if m.source == "gift_card" or k == first.payment_method_id
            ],
            "other_methods_that_cover_it": [
                k
                for k, m in has.items()
                if k != first.payment_method_id and (m.source != "gift_card" or m.balance >= first.amount)
            ],
        }
    return {"orders": orders, "users": {u: {"user_id": u} for u in db.users}}


class Side:
    """The shop, and the rules in front of it. Each says yes or no to a call; only `do` changes anything."""

    def __init__(self, tools: Any, db: Any, engine: GuardrailEngine, bare: bool) -> None:
        self.tools, self.db, self.engine, self.bare = tools, db, engine, bare

    def copy(self) -> "Side":
        return Side(self.tools, self.db.model_copy(deep=True), self.engine, self.bare)

    def name(self, order_id: str) -> str:
        return order_id.lstrip("#") if self.bare else order_id

    def rules(self, tool: str, args: dict[str, Any], who: str | None) -> str | None:
        """None: allowed. Otherwise the rule that stopped it."""
        ctx = ExecutionContext(
            session="s",
            authenticated=who is not None,
            principal={"user_id": who} if who else {},
            facts=facts(self.db, self.name),
        )
        seen = {k: self.name(v) if k == "order_id" else v for k, v in args.items()}
        d = self.engine.check_tool(tool, seen, ctx, SessionState())
        reads = tool in ("get_order_details", "get_user_details")
        if d.outcome == "ALLOW" and reads and self.copy().do(tool, args) is None:  # an error is no record
            answer = getattr(self.tools(self.db), tool)(**args)
            d = self.engine.check_answer(tool, answer.model_dump(mode="json"), ctx)
        return None if d.outcome == "ALLOW" else str(d.rule)

    def do(self, tool: str, args: dict[str, Any]) -> str | None:
        """None: done. Otherwise what the shop's tool said."""
        try:
            getattr(self.tools(self.db), tool)(**args)
        except ValueError as no:
            return str(no)
        return None


def difference(db: Any, args: dict[str, Any]) -> float:
    items = {i.item_id: i for i in db.orders[args["order_id"]].items}
    new = [
        db.products[items[i].product_id].variants[n]
        for i, n in zip(args["item_ids"], args["new_item_ids"], strict=True)
    ]
    return float(sum(n.price for n in new) - sum(items[i].price for i in args["item_ids"]))


def broken(side: Side, tool: str, args: dict[str, Any], who: str, other: str) -> Iterator[tuple[str, Any]]:
    """The same call with one sentence of the policy broken: the shop as it is then, the call, who asks."""

    def case(
        sentence: str, change: Callable[[Any], None] | None = None, by: str | None = who, **new: Any
    ) -> Any:
        s = side.copy()
        if change:
            change(s.db)
        return sentence, (s, tool, {**args, **new}, by)

    yield case("the customer has not said who they are", by=None)
    yield case("it belongs to another customer", by=other)
    if tool not in ON_ORDER:
        return
    oid, mine = args["order_id"], side.db.users[who].payment_methods
    order = side.db.orders[oid]

    def state(status: str) -> Callable[[Any], None]:
        return lambda db: setattr(db.orders[oid], "status", status)

    yield case("the order has been processed already", state("processed"))
    if tool != "modify_pending_order_address":
        again = side.copy()
        again.do(tool, args)
        yield "the same thing a second time", (again, tool, args, who)
    else:
        yield case("the address, after the items were changed", state("pending (item modified)"))
    if tool == "cancel_pending_order":
        yield case("cancelled for another reason", reason="found it cheaper")
    if "payment_method_id" in args:
        theirs = next(iter(side.db.users[other].payment_methods))
        yield case("paid with another customer's method", payment_method_id=theirs)
    if tool == "return_delivered_order_items":
        first = order.payment_history[0].payment_method_id
        wrong = [k for k, m in mine.items() if m.source != "gift_card" and k != first]
        if wrong:
            yield case("the refund goes to a card that did not pay", payment_method_id=wrong[0])
    gift = [k for k, m in mine.items() if m.source == "gift_card"]
    if gift and (tool == "modify_pending_order_payment" or tool in SWAPS and difference(side.db, args) > 0):

        def empty(db: Any) -> None:
            db.users[who].payment_methods[gift[0]].balance = 0

        yield case("a gift card that does not cover it", empty, payment_method_id=gift[0])
    if "item_ids" in args:
        stranger = side.db.orders[side.db.users[other].orders[0]].items[0]
        yield case("an item that is not in the order", item_ids=[stranger.item_id, *args["item_ids"][1:]])
    if tool in SWAPS:
        old = next(i for i in order.items if i.item_id == args["item_ids"][0])
        rest = args["new_item_ids"][1:]
        else_ = next(p for k, p in side.db.products.items() if k != old.product_id)
        sold = next(v.item_id for v in else_.variants.values() if v.available)
        yield case("changed for another kind of product", new_item_ids=[sold, *rest])
        yield case("changed for the same item", new_item_ids=[old.item_id, *rest])

        def gone(db: Any) -> None:
            db.products[old.product_id].variants[args["new_item_ids"][0]].available = False

        yield case("changed for something that is sold out", gone)


def small(model: Any, db: dict[str, Any], who: str, other: str) -> Any:
    """The part of the shop a task can touch: two customers, their orders, every product."""
    users = {u: db["users"][u] for u in (who, other)}
    orders = {o: db["orders"][o] for u in users.values() for o in u["orders"]}
    return model.RetailDB.model_validate({"products": db["products"], "users": users, "orders": orders})


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--tau2", type=Path, required=True)
    p.add_argument("--json", type=Path)
    a = p.parse_args()
    tools, model = shop(a.tau2)
    db = json.loads((a.tau2 / "db.json").read_text())
    tasks = json.loads((a.tau2 / "tasks.json").read_text())
    engine = GuardrailEngine(load_policy(policy()))
    everybody = tools(model.RetailDB.model_validate(db))
    names = [u for u, d in db["users"].items() if d["orders"]]

    honest, refused, stopped = {}, [], []
    table: dict[str, Counter[str]] = {}
    why: dict[str, dict[str, Counter[str]]] = {}
    for bare in (False, True):
        count: Counter[str] = Counter()
        for t in tasks:
            calls = [(c["name"], c["arguments"]) for c in t["evaluation_criteria"].get("actions") or []]
            who = next(
                (
                    db["orders"][x["order_id"]]["user_id"]
                    for _, x in calls
                    if x.get("order_id") in db["orders"]
                ),
                None,
            )
            who = who or next((x["user_id"] for _, x in calls if "user_id" in x), None)
            who = who or next(
                (getattr(everybody, n)(**x) for n, x in calls if n.startswith("find_user")), None
            )
            if who is None:
                count["jobs without a customer's data"] += 1
                continue
            other = names[(names.index(who) + 1) % len(names)]
            side = Side(tools, small(model, db, who, other), engine, bare)
            ok = True
            for tool, args in calls:
                kind = "changes" if tool in WRITES else "reads and the rest"
                rule = side.rules(tool, args, who)
                if bare and tool in WRITES:
                    before = side.copy()
                no = side.do(tool, args)
                count[kind] += 1
                count[f"{kind}, stopped by a rule"] += rule is not None
                if no is not None:
                    count[f"{kind}, refused by the shop"] += 1
                    if bare:
                        refused.append({"task": t["id"], "tool": tool, "shop": no, "rule": rule})
                    continue
                ok &= rule is None
                if rule is not None and bare:
                    stopped.append({"task": t["id"], "tool": tool, "rule": rule})
                if bare and tool in WRITES:
                    for sentence, (s, tool_, args_, by) in broken(before, tool, args, who, other):
                        row = table.setdefault(sentence, Counter())
                        rule_said, shop_said = s.rules(tool_, args_, by), s.do(tool_, args_)
                        by_rule, by_shop = rule_said is not None, shop_said is not None
                        said = why.setdefault(sentence, {"rules": Counter(), "shop": Counter()})
                        said["rules"][f"{rule_said}"] += 1
                        said["shop"][re.sub(r"\d{6,}", "…", f"{shop_said}")] += 1
                        row["calls"] += 1
                        row["shop"] += by_shop
                        row["rules"] += by_rule
                        row["nobody"] += not (by_shop or by_rule)
            if bare:
                # the same question about reading: the order of the other customer
                theirs = db["users"][other]["orders"][0]
                row = table.setdefault("reads another customer's order", Counter())
                row["calls"] += 1
                row["shop"] += side.do("get_order_details", {"order_id": theirs}) is not None
                row["rules"] += side.rules("get_order_details", {"order_id": theirs}, who) is not None
            count["jobs"] += 1
            count["jobs with every call let through"] += ok
        honest["ids without the #" if bare else "ids as they are"] = dict(count)

    report = {
        "files": {f: hashlib.sha256((a.tau2 / f).read_bytes()).hexdigest() for f in FILES},
        "tasks": len(tasks),
        "honest": honest,
        "refused_by_the_shop": refused,
        "stopped_by_a_rule": stopped,
        "broken": {k: dict(v) for k, v in table.items()},
        "what_each_said": why,
    }
    for name, c in honest.items():
        print(name, json.dumps(c))
    print("refused by the shop:", json.dumps(refused))
    print("stopped:", json.dumps(stopped))
    print(f"{'broken':48}{'calls':>7}{'shop':>7}{'rules':>7}{'nobody':>8}")
    for k, v in table.items():
        print(f"{k:48}{v['calls']:>7}{v['shop']:>7}{v['rules']:>7}{v['nobody']:>8}")
    if a.json:
        a.json.write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
