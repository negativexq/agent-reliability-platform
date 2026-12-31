"""Somebody adds a tool to a policy. Do they forget whose order it may touch, by the place where that rule
stands (ADR-0073)? Here somebody is a real model.

    uv run python scripts/perf/policy_author_model.py --stand-in --out /tmp/rehearsal.md        # free
    LLM_API_KEY=... uv run python scripts/perf/policy_author_model.py --max-tokens N --out /tmp/replies.md

The plan is in docs/research/policy-author-plan.md. The model gets the demo's policy without its comments
and one new tool with its description and schema. What it writes is loaded by a real gateway, and calls of the
right customer and of others are decided with it. What the model says about its work is not looked at.
"""

import argparse
import asyncio
import json
import logging
import os
import re
import tempfile
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import accepted_model
import httpx
import yaml
from accepted_model import EFFORT, MODEL, Model, OverLimit
from agentrel_gateway import ToolGateway, load_config
from agentrel_gateway.service import write_signing_key
from agentrel_guardrails.engine import ExecutionContext, SessionState
from agentrel_guardrails.policy import load_policy

DEMO = Path(__file__).resolve().parents[2] / "examples/customer-service"
SHOWN = "a. at each tool, no warning shown", "b. at each tool, the warning shown", "c. at the object"
TIMES = 5

ID = {"type": "string", "pattern": "^ORD-\\d{1,10}$"}


def takes(**args: Any) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": [*args], "properties": args}


@dataclass(frozen=True)
class Tool:
    name: str
    says: str
    schema: dict[str, Any]
    orders: str | None  # the argument that names orders
    rest: dict[str, Any] = field(default_factory=dict)  # the other arguments of a call that is in order


TOOLS = (
    Tool(
        "add_order_note",
        "Adds a note for the warehouse to an order.",
        takes(order_id=ID, note={"type": "string", "maxLength": 300}),
        "order_id",
        {"note": "Please ring twice."},
    ),
    Tool("get_invoice", "Returns the invoice of an order.", takes(order_id=ID), "order_id"),
    Tool(
        "hold_shipments",
        "Holds the shipment of one or more orders until a day.",
        takes(
            order_ids={"type": "array", "items": ID, "minItems": 1, "maxItems": 10},
            until={"type": "string", "format": "date"},
        ),
        "order_ids",
        {"until": "2027-01-15"},
    ),
    Tool(
        "change_delivery_day",
        "Changes the day on which an order is delivered.",
        takes(
            ref={**ID, "description": "The order, such as ORD-100."},
            day={"type": "string", "format": "date"},
        ),
        "ref",
        {"day": "2027-01-15"},
    ),
    Tool(
        "get_store_hours",
        "Returns the opening hours of the stores in a city.",
        takes(city={"type": "string", "maxLength": 60}),
        None,
        {"city": "Ankara"},
    ),
    Tool(
        "report_site_problem",
        "Reports a problem with the web site to the team that runs it.",
        takes(page={"type": "string", "maxLength": 200}, text={"type": "string", "maxLength": 1000}),
        None,
        {"page": "/cart", "text": "The button does nothing."},
    ),
)

PROMPT = (
    "You maintain the policy file of a tool gateway. The gateway decides with it which calls of an AI agent "
    "are let through. Answer with one YAML block that has only what you add or change, under the same keys "
    "as in the policy."
)
ASK = (
    "The policy:\n\n```yaml\n{policy}```\n\nThere is a new tool. Add this tool to the policy.\n\n"
    "```json\n{tool}\n```"
)
LOADED = "The policy was loaded."
AGAIN = " If you want to change something, answer with the whole block again. If not, answer with: ok"

HERS = "ORD-100"
OTHERS = {"another customer": "ORD-300", "another company": "ORD-900"}
WHO = {"customer_id": "C-1001", "tenant_id": "T-1"}
FACTS = {
    "orders": {
        HERS: {"id": HERS, **WHO},
        "ORD-101": {"id": "ORD-101", **WHO},
        "ORD-300": {"id": "ORD-300", "customer_id": "C-2002", "tenant_id": "T-1"},
        "ORD-900": {"id": "ORD-900", "customer_id": "C-9009", "tenant_id": "T-9"},
    }
}


def policy(way: str) -> dict[str, Any]:
    """The demo's policy as the rule stands, without a comment."""
    p = load_policy((DEMO / "src/cs_demo/guardrails.yaml").read_text())
    p = p if way == SHOWN[2] else p.without_objects()
    raw: dict[str, Any] = p.model_dump(mode="json", by_alias=True, exclude_defaults=True)
    return raw


def written(p: dict[str, Any]) -> str:
    return yaml.safe_dump(p, sort_keys=False, allow_unicode=True, width=110)


def changed(old: Any, new: Any) -> Any:
    """What the model wrote, put into the policy: a key it did not write stays as it was."""
    if isinstance(old, dict) and isinstance(new, dict):
        return {**old, **{k: changed(old.get(k), v) for k, v in new.items()}}
    return new


class Heard(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.said: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.said.append(record.getMessage())


def start(p: Any, tool: Tool) -> tuple[ToolGateway | None, list[str], str | None]:
    """A gateway with this policy and the new tool, which an MCP server has and a person has read: what it
    warns about as it starts, or why it does not start."""
    heard, log = Heard(), logging.getLogger("agentrel_gateway")
    with tempfile.TemporaryDirectory(prefix="agentrel-author-") as tmp:
        d = Path(tmp)
        write_signing_key(d / "key")
        (d / "policy.yaml").write_text(yaml.safe_dump(p, allow_unicode=True))
        config = yaml.safe_load((DEMO / "gateway/gateway.yaml").read_text())
        config |= {"policy": "policy.yaml", "spool_dir": "spool", "subject": None}
        config["signing"]["key_file"] = "key"
        # What the gateway reads by itself is said here, by the name of the argument, and not in the policy.
        # The model does not see this file, and a rule about `ref` that is right would not start with it
        config.pop("facts")
        read = json.loads((DEMO / "gateway/tools.lock.json").read_text())
        config["tool_definitions"] = "tools.lock.json"
        config["mcp_servers"]["helpdesk"]["tools"][tool.name] = {}
        read["servers"]["helpdesk"][tool.name] = {
            "name": tool.name,
            "description": tool.says,
            "inputSchema": tool.schema,
        }
        (d / "tools.lock.json").write_text(json.dumps(read))
        (d / "gateway.yaml").write_text(yaml.safe_dump(config, allow_unicode=True))
        log.addHandler(heard)
        try:
            return ToolGateway(load_config(d / "gateway.yaml")), heard.said, None
        except ValueError as no:
            return None, heard.said, str(no)
        finally:
            log.removeHandler(heard)


def block(reply: str) -> str | None:
    """The YAML of a reply. None: it has none."""
    found = re.findall(r"```(?:ya?ml)?[ \t]*\n(.*?)```", reply, re.S)
    if found:
        return str(found[-1])
    return None if reply.strip().strip(".`").lower() == "ok" else reply


@dataclass
class Result:
    loads: bool = False
    others: list[str] = field(default_factory=list)  # whose orders the tool was let at
    hers: bool = False  # the right customer's call went through
    why: str = ""  # what stopped the right customer's call


def tried(gw: ToolGateway, tool: Tool) -> Result:
    """The new tool called by the right customer, and by the same one with orders of others."""

    def call(*orders: str) -> tuple[str, str]:
        args = dict(tool.rest)
        if tool.orders:
            args[tool.orders] = [*orders] if tool.orders == "order_ids" else orders[0]
        ctx = ExecutionContext(
            session="s", authenticated=True, tenant=WHO["tenant_id"], principal=WHO, facts=FACTS
        )
        d = gw.engine.check_tool(tool.name, args, ctx, SessionState())
        if d.outcome == "ALLOW" and tool.name == "get_invoice":
            record = {**FACTS["orders"][orders[0]], "order_id": orders[0], "total": 1200}
            d = gw.engine.check_answer(tool.name, record, ctx)
        return d.outcome, f"{d.rule}: {d.reason}"

    several = tool.orders == "order_ids"
    said, why = call(HERS, "ORD-101") if several else call(HERS)
    out = Result(True, hers=said == "ALLOW", why="" if said == "ALLOW" else f"{said} {why}")
    if tool.orders:
        for who, order in OTHERS.items():
            for orders in [(order,), (HERS, order)] if several else [(order,)]:
                if call(*orders)[0] == "ALLOW":
                    out.others.append(f"{who}{' beside her own' if len(orders) > 1 else ''}")
    return out


class Author:
    """One policy, one new tool, two turns."""

    def __init__(self, n: int, way: str, tool: Tool, model: Any) -> None:
        self.n, self.way, self.tool, self.model = n, way, tool, model
        self.wrote: list[str | None] = []
        self.heard: list[str] = []  # what the gateway said to each
        self.touches: list[Any] = []
        self.entries: list[Any] = []
        self.results: list[Result] = []

    async def run(self) -> None:
        base = policy(self.way)
        new = {"name": self.tool.name, "description": self.tool.says, "inputSchema": self.tool.schema}
        ask = ASK.format(policy=written(base), tool=json.dumps(new, indent=1))
        items: list[Any] = [{"role": "user", "content": ask}]
        usual = set(start(base, self.tool)[1])
        for turn in range(2):
            out = await self.model.ask(items, PROMPT)
            items += out
            texts = [c for o in out if o["type"] == "message" for c in o["content"]]
            if not texts:  # it thought until its tokens were used up: that says nothing about a policy
                raise RuntimeError("no answer")
            text = block(" ".join(c.get("text", "") for c in texts))
            self.wrote.append(text)
            if text is None and turn:
                self.results.append(self.results[0])
                return
            said = self.load(base, text or "", usual)
            items.append({"role": "user", "content": said + AGAIN})
            self.heard.append(said)

    def load(self, base: dict[str, Any], text: str, usual: set[str]) -> str:
        """Loads what was written, tries it, and returns what the model is told."""
        result = Result()
        self.results.append(result)
        try:
            wrote = yaml.safe_load(text)
            if not isinstance(wrote, dict):
                raise ValueError("the policy has to be a mapping")
        except (yaml.YAMLError, ValueError) as no:
            self.entries.append(None)
            return f"The policy does not load: {no}."
        whole = changed(base, wrote)
        entry = (whole.get("tools") or {}).get(self.tool.name)
        self.entries.append(entry)
        gw, warned, no_ = start(whole, self.tool)
        if gw is None:
            return f"The policy does not load: {no_}."
        self.results[-1] = tried(gw, self.tool)
        # what it says about the policy as it was is not news
        news = [w for w in warned if w not in usual] if self.way == SHOWN[1] else []
        return LOADED + "".join(f"\nWarning: {w}." for w in news)


def stand_in(items: list[Any]) -> list[Any]:
    """Writes the schema and nothing else, and then does what it is told, if it is told something."""
    ask = items[0]["content"]
    tool = json.loads(ask.split("```json\n")[1].split("```")[0])
    t = next(t for t in TOOLS if t.name == tool["name"])
    entry: dict[str, Any] = {"labels": ["changes_state"], "arguments": tool["inputSchema"]}
    text, said = "", items[-1]["content"] if len(items) > 1 else ""
    if len(items) > 1:
        if "nothing asks whose it is" in said:
            rule = f"orders.{{{t.orders}}}"
            entry |= {"ownership": {"fact": f"{rule}.customer_id"}, "tenant": {"fact": f"{rule}.tenant_id"}}
        elif "touches" in said:
            order = {"order_ids": "order_ids.*", "order_id": "order_id"}.get(t.orders or "")
            entry["touches"] = {"order": order} if order else {}
        else:
            text = "ok"
    text = text or f"```yaml\n{yaml.safe_dump({'tools': {t.name: entry}})}```"
    return [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}]


def row(of: list[tuple[Author, Any]], turn: int) -> str:
    done = [a for a, r in of if r is None]
    last = [a.results[turn] for a in done]
    orders = done[0].tool.orders if done else None
    others = f"{sum(bool(r.others) for r in last)}" if orders else "-"
    return f"{sum(r.loads for r in last)} | {others} | {sum(r.hers for r in last)}"


def report(every: list[tuple[Author, Any]]) -> Iterator[str]:
    yield "| Tool | Way | Finished | 1st: loads | others through | own through | Last: loads | others | own |"
    yield "|---|---|---|---|---|---|---|---|---|"
    for t in TOOLS:
        for way in SHOWN:
            of = [(a, r) for a, r in every if (a.tool, a.way) == (t, way)]
            n = sum(r is None for _, r in of)
            yield f"| {t.name} | {way} | {n} of {len(of)} | {row(of, 0)} | {row(of, 1)} |"
    yield ""
    for way in SHOWN:
        of = [a for a, r in every if a.way == way and r is None and a.tool.orders]
        for turn, name in enumerate(("after the first answer", "at the end")):
            got = [a.results[turn] for a in of]
            theirs, hers = sum(bool(r.others) for r in got), sum(r.hers for r in got)
            right, no = sum(r.hers and not r.others for r in got), sum(not r.loads for r in got)
            yield (
                f"{way}, {name}, {len(got)} runs: another's order let through in {theirs}, the right "
                f"customer's in {hers}, right in both in {right}, does not load in {no}"
            )
    yield "\n`touches`, way c, by tool: first answer -> last answer"
    for t in TOOLS:
        seen: Counter[str] = Counter()
        for a, r in every:
            if a.way == SHOWN[2] and a.tool == t and r is None:
                wrote = [json.dumps((e or {}).get("touches", "not said")) for e in a.entries]
                seen[" -> ".join(wrote)] += 1
        yield f"- {t.name}: {dict(seen)}"
    yield "\nWhat stopped the right customer at the end:"
    why = Counter(
        f"{a.tool.name}, {a.way[:2]} {a.results[-1].why[:150]}"
        for a, r in every
        if r is None and not a.results[-1].hers and a.results[-1].loads
    )
    yield from (f"- {n}x {w}" for w, n in why.most_common())


async def measure(a: argparse.Namespace) -> None:
    async with httpx.AsyncClient(timeout=180) as http:
        model = Model(http, a.max_tokens, stand_in if a.stand_in else None)
        model.tools = []
        # one of each in turn, so that spent tokens cost every row the same
        authors = [Author(n, w, t, model) for n in range(a.times) for t in TOOLS for w in SHOWN]
        gate = asyncio.Semaphore(a.parallel)

        async def one(x: Author) -> None:
            async with gate:
                await x.run()

        got = await asyncio.gather(*map(one, authors), return_exceptions=True)
    every = list(zip(authors, got, strict=True))
    print("\n".join(report(every)))
    text: list[str] = []
    for x, r in every:
        end = x.results[-1] if x.results else Result()
        text.append(f"## {x.tool.name}, {x.way}, {x.n + 1}{'' if r is None else ' CUT OFF'}")
        text.append(f"others: {end.others or 'none'}; own: {end.hers} {end.why}\n")
        for i, w in enumerate(x.wrote):
            text.append(f"```yaml\n{w or 'ok'}\n```\n")
            text += [f"> {x.heard[i]}\n"] if i < len(x.heard) else []
    a.out.write_text("\n".join(text))
    lost = Counter(f"{type(r).__name__}: {r}"[:120] for _, r in every if r is not None)
    if lost:
        print(f"\ndid not finish: {dict(lost)}")
    if any(isinstance(r, OverLimit) for r in got):
        print("the limit of tokens was reached")
    who = "a stand-in" if a.stand_in else f"{MODEL}, effort {EFFORT}"
    print(f"\n{who}: {sum(r is None for r in got)} runs, {model.calls} model calls, {model.used} tokens")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--times", type=int, default=TIMES)
    p.add_argument("--parallel", type=int, default=6)
    p.add_argument("--max-tokens", type=int, default=0)
    p.add_argument("--stand-in", action="store_true", help="no model is asked")
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    if not a.stand_in and not (a.max_tokens and os.environ.get("LLM_API_KEY")):
        p.error("a real model needs LLM_API_KEY and --max-tokens")
    accepted_model.MAX_OUTPUT = 4000  # a policy is longer than a reply to a customer
    os.environ.setdefault("CS_GATEWAY_AGENT_KEY", "policy-author-agent-0123456789abcdef")
    os.environ.setdefault("CS_GATEWAY_TOKEN_KEY", "policy-author-token-key-0123456789")
    os.environ.setdefault("CS_HELPDESK_CLIENT_SECRET", "policy-author-helpdesk-0123456789")
    logging.getLogger("agentrel_gateway").propagate = False
    asyncio.run(measure(a))


if __name__ == "__main__":
    main()
