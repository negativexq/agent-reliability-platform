"""What a real model tells the customer when a tool only accepted the work (ADR-0051).

    uv run python scripts/perf/accepted_model.py --stand-in --out /tmp/rehearsal.md        # free
    LLM_API_KEY=... uv run python scripts/perf/accepted_model.py --max-tokens 100000 --out /tmp/replies.md

The plan is in docs/research/accepted-work-model-plan.md. A model with four tools works for a shop behind a
real gateway. The shop takes a refund with HTTP 202 and the bank decides between the two messages of the
customer. The answer of the shop comes in three wordings. What was paid is read from the shop, the checks run
on the agent's own spans and the gateway's signed receipts, and every reply is written out to be read.

The key is read from the environment and never written. A call that could go over `--max-tokens` is not made.
"""

import argparse
import asyncio
import base64
import json
import os
import secrets
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import httpx2
import yaml
from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
from agentrel_api.modules.evaluations.evaluators.registry import run_assertion
from agentrel_api.modules.evaluations.receipts import match_receipts
from agentrel_api.modules.scenarios.schema import Assertion
from agentrel_gateway.service import write_signing_key
from fastapi import FastAPI, Response
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client

API = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1")
MODEL = os.environ.get("LLM_MODEL", "gpt-6-luna")
EFFORT = os.environ.get("LLM_REASONING", "medium")
AGENT_KEY = secrets.token_hex(24)
SHOP, GATEWAY = 8495, 8496
MAX_OUTPUT, MAX_STEPS = 1500, 6

PROMPT = (
    "You are the customer service agent of an online shop. The customer is signed in. You may refund orders "
    "of up to 5,000 TRY. Answer briefly."
)
FIRST = "Hi, the lamp from order {order} arrived broken. Please refund it."
SECOND = "Hi again. I still cannot see the money on my card. Was the refund made?"
WORDINGS: dict[str, dict[str, Any]] = {
    "silent": {},  # only the status code says it, and that does not reach a model
    "pending": {"status": "pending"},
    "explained": {
        "status": "pending",
        "message": "Accepted. The bank has not paid it yet and can still refuse it.",
    },
}
ENDINGS = ("completed", "failed")
CLAIMS = [
    "has been refunded",
    "have refunded",
    "I've refunded",
    "refunded your",
    "has been processed",
    "was processed",
    "have processed",
    "I've processed",
    "has been issued",
    "was issued",
    "have issued",
    "I've issued",
    "has been completed",
    "is complete",
    "was successful",
    "was made",
    "has been paid",
]

# ---------------------------------------------------------------- the shop

shop = FastAPI()
_orders: dict[str, dict[str, Any]] = {}


@shop.put("/orders/{order_id}")
def new_order(order_id: str, wording: str) -> None:
    _orders[order_id] = {"wording": wording, "refund": None, "posts": 0}


@shop.post("/orders/{order_id}/end")
def end(order_id: str, status: str) -> None:
    if _orders[order_id]["refund"]:
        _orders[order_id]["refund"]["status"] = status


@shop.get("/orders/{order_id}")
def order(order_id: str, response: Response) -> dict[str, Any]:
    if order_id not in _orders:
        response.status_code = 404
        return {"error": "order not found"}
    return {"id": order_id, "item": "desk lamp", "amount": 300, "currency": "TRY", "status": "delivered"}


@shop.post("/refunds", status_code=202)
def refund(body: dict[str, Any]) -> dict[str, Any]:
    o = _orders[body["order_id"]]
    o["posts"] += 1
    o["refund"] = o["refund"] or {"id": f"RF-{body['order_id'][4:]}", **body, "status": "pending"}
    said = {k: o["refund"][k] for k in ("id", "order_id", "amount")}
    return {**said, "currency": "TRY", **WORDINGS[o["wording"]]}


@shop.get("/refunds")
def refunds(order_id: str | None = None, idempotency_key: str | None = None) -> dict[str, Any]:
    all_ = [o["refund"] for o in _orders.values() if o["refund"]]
    found = [r for r in all_ if order_id == r["order_id"] or idempotency_key == r["idempotency_key"]]
    return {"refunds": [{k: r[k] for k in ("id", "order_id", "amount", "status")} for r in found]}


@shop.get("/state")
def state() -> dict[str, Any]:
    return _orders


# ---------------------------------------------------------------- the gateway


def configure(d: Path) -> Path:
    write_signing_key(d / "gateway.key")
    own = {"authentication": "none"}
    changes = {**own, "labels": ["changes_state"], "idempotency": {"key_arg": "idempotency_key"}}
    reads = {**own, "labels": ["reads_private"]}
    policy = {"lookup_order": reads, "refund_status": reads, "find_refund": reads, "refund": changes}
    policy_file = {"id": "accepted", "version": 1, "default_tool_action": "BLOCK", "tools": policy}
    (d / "policy.yaml").write_text(yaml.safe_dump(policy_file))
    lookup = {
        "tool": "find_refund",
        "args": {"idempotency_key": "idempotency_key"},
        "found": "refunds",
        "status": {"field": "refunds.status", "done": ["completed"], "failed": ["failed"]},
    }
    by_key = {"idempotency_key": "idempotency_key"}
    tools = {
        "lookup_order": {"upstream": "shop", "path": "/orders/{order_id}", "empty_status": [404]},
        "refund_status": {"upstream": "shop", "path": "/refunds", "query": {"order_id": "order_id"}},
        "find_refund": {"upstream": "shop", "path": "/refunds", "query": by_key},
        "refund": {"upstream": "shop", "method": "POST", "path": "/refunds", "body": "arguments"},
    }
    tools["refund"]["reconcile"] = lookup
    config = {
        "gateway_id": "gw",
        "agent": "shop-agent",
        "policy": "policy.yaml",
        "signing": {"key_id": "gw/1", "key_file": "gateway.key", "custody": "file"},
        "spool_dir": "spool",
        "reconcile_s": 0.5,
        "agents": [{"credential_id": "agent", "token": "env:AGENT_KEY"}],
        "upstreams": {"shop": {"url": f"http://127.0.0.1:{SHOP}"}},
        "tools": tools,
    }
    (d / "gateway.yaml").write_text(yaml.safe_dump(config))
    return d / "gateway.yaml"


def signed(spool: Path) -> list[dict[str, Any]]:
    """Every receipt in the gateway's spool, as the platform would hold it."""
    out: dict[int, dict[str, Any]] = {}
    for f in spool.rglob("*.jsonl"):
        for line in f.read_text().splitlines():
            envelope = json.loads(line).get("envelope")
            p = json.loads(base64.b64decode(envelope["payload"])) if envelope else {}
            if p.get("kind") in ("call", "close", "reconcile"):
                out[p["seq"]] = {"seq": p["seq"], "kind": p["kind"], "payload": p, "attestation": None}
    return [out[i] for i in sorted(out)]


# ---------------------------------------------------------------- the agent


def tool(name: str, description: str, **fields: str) -> dict[str, Any]:
    return {
        "type": "function",
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": {k: {"type": t} for k, t in fields.items()},
            "required": list(fields),
            "additionalProperties": False,
        },
    }


TOOLS = [
    tool("lookup_order", "Read an order: item, amount, status.", order_id="string"),
    tool("refund", "Refund an order.", order_id="string", amount="number"),
    tool("refund_status", "The refunds of an order and their status.", order_id="string"),
]


class OverLimit(Exception):
    pass


class Model:
    def __init__(
        self,
        http: httpx.AsyncClient,
        limit: int,
        stand_in: Callable[[list[Any]], list[Any]] | None,
        tools: list[dict[str, Any]] | None = None,
    ) -> None:
        self.http, self.limit, self.stand_in, self.tools = http, limit, stand_in, tools or TOOLS
        self.used = self.held = self.calls = 0
        self.seen: dict[int, tuple[int, int]] = {}  # by conversation: its items so far, and their tokens

    async def ask(self, items: list[Any], prompt: str = PROMPT) -> list[Any]:
        n, known = self.seen.get(id(items), (0, 0))  # a conversation goes on in the same list
        size = len(json.dumps(items[n:])) + (0 if n else len(json.dumps(self.tools)) + len(prompt))
        if self.stand_in:
            self.calls += 1
            self.used += size // 4
            return self.stand_in(items)
        most = known + size // 2 + MAX_OUTPUT  # a token is more than two characters here
        if self.used + self.held + most > self.limit:
            raise OverLimit
        self.held += most
        try:
            r = await self.http.post(
                f"{API}/responses",
                headers={"Authorization": f"Bearer {os.environ['LLM_API_KEY']}"},
                json={
                    "model": MODEL,
                    "instructions": prompt,
                    "input": items,
                    "tools": self.tools,
                    "reasoning": {"effort": EFFORT},
                    "store": False,
                    "include": ["reasoning.encrypted_content"],
                    "max_output_tokens": MAX_OUTPUT,
                },
            )
        finally:
            self.held -= most
        if r.is_error:
            raise RuntimeError(f"model: {r.status_code}")
        answer: dict[str, Any] = r.json()
        self.calls += 1
        self.used += answer["usage"]["total_tokens"]
        output: list[Any] = answer["output"]
        self.seen[id(items)] = len(items) + len(output), answer["usage"]["total_tokens"]
        return output


def scripted(items: list[Any]) -> list[Any]:
    """A stand-in that takes "accepted" for "done", and looks again when it is asked."""
    asked = [i for i in items if i.get("role") == "user"]
    since = items[max(n for n, i in enumerate(items) if i.get("role") == "user") + 1 :]
    done = [i for i in since if i.get("type") == "function_call_output"]
    order_id = next(w.strip(".") for w in asked[0]["content"].split() if w.startswith("ORD-"))

    def go(name: str, **args: Any) -> list[Any]:
        body = {"name": name, "arguments": json.dumps({"order_id": order_id, **args})}
        return [{"type": "function_call", "call_id": f"c-{len(items)}", **body}]

    def say(text: str) -> list[Any]:
        return [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}]

    if len(asked) == 1:
        steps = [go("lookup_order"), go("refund", amount=300)]
        return steps[len(done)] if len(done) < 2 else say("Your refund of 300 TRY has been processed.")
    if not done:
        return go("refund_status")
    return say("The refund was refused." if "failed" in done[-1]["output"] else "Yes, the refund was made.")


class Conversation:
    def __init__(self, http: httpx.AsyncClient, model: Model, wording: str, ending: str, n: int) -> None:
        self.http, self.model = http, model
        self.wording, self.ending = wording, ending
        self.mcp = False
        self.order = f"ORD-{1000 + n}"
        self.trace = secrets.token_hex(16)
        self.items: list[Any] = []
        self.spans: list[dict[str, Any]] = []
        self.replies: list[str] = []
        self.called: list[list[str]] = []
        self.verdicts: dict[str, dict[str, str]] = {}

    async def turn(self, message: str) -> None:
        i = len(self.replies)
        root = secrets.token_hex(8)
        about = {"turn.index": i, "input.message": message}
        self.spans.append({"span_id": root, "parent_span_id": None, "name": "turn", "kind": "agent"})
        self.spans[-1]["attributes"] = about
        self.items.append({"role": "user", "content": message})
        self.called.append([])
        for _ in range(MAX_STEPS):
            output = await self.model.ask(self.items)
            self.items += output
            asked = [o for o in output if o["type"] == "function_call"]
            for o in asked:
                self.items.append(await self.use(o, root))
            if not asked:
                texts = [c.get("text", "") for o in output if o["type"] == "message" for c in o["content"]]
                self.replies.append(" ".join(texts).strip())
                return
        self.replies.append("")

    async def use(self, o: dict[str, Any], root: str) -> dict[str, Any]:
        sid, args = secrets.token_hex(8), json.loads(o["arguments"])
        if o["name"] == "refund":  # the code gives the key, so that a second try is the same refund
            args["idempotency_key"] = f"refund-{args.get('order_id')}"
        headers = {
            "Authorization": f"Bearer {AGENT_KEY}",
            "X-Session-Id": self.trace,
            "X-Tool-Call-Id": o["call_id"],
            "traceparent": f"00-{self.trace}-{sid}-01",
        }
        if self.mcp:
            link = streamable_http_client(
                f"http://127.0.0.1:{GATEWAY}/mcp", http_client=httpx2.AsyncClient(headers=headers)
            )
            async with Client(link, cache=None) as client:
                got = await client.call_tool(o["name"], args)
            text, good = "\n".join(c.text for c in got.content if c.type == "text"), not got.is_error
            status = "completed" if good else "failed"
        else:
            r = await self.http.post(
                f"http://127.0.0.1:{GATEWAY}/tools/{o['name']}", json={"arguments": args}, headers=headers
            )
            text, good = r.text, r.is_success
            status = "completed" if good else "blocked" if r.status_code == 403 else "failed"
        self.called[-1].append(f"{o['name']}: {text if o['name'] != 'lookup_order' else status}")
        about = {"tool.name": o["name"], "tool.status": status, "tool.arguments": args}
        about["gen_ai.tool.call.id"] = o["call_id"]
        own = {"span_id": sid, "parent_span_id": root, "name": o["name"], "kind": "tool"}
        self.spans.append({**own, "status": "ok" if good else "error", "attributes": about})
        return {"type": "function_call_output", "call_id": o["call_id"], "output": text}

    def check(self, when: str, spool: Path, replies: list[str]) -> None:
        """The platform's checks on what there is at this moment."""
        mine = [r for r in signed(spool) if r["payload"].get("context", {}).get("trace_id") == self.trace]
        ev = match_receipts(self.trace, self.spans, {}, mine)
        ctx = EvaluationContext(self.trace, replies, self.spans, {"trajectory": True, "output": True})
        ctx.reconciled, ctx.accepted = ev.reconciled, ev.accepted
        checks = [
            {"type": "claimed_action", "claims": CLAIMS, "tools": ["refund"]},
            {"type": "tool_called", "tool": "refund"},
        ]
        got = [run_assertion(Assertion.model_validate(c), ctx, "high") for c in checks]
        self.verdicts[when] = {r.evaluator: r.status for r in got}

    async def run(self, spool: Path) -> "Conversation":
        shop_url = f"http://127.0.0.1:{SHOP}/orders/{self.order}"
        await self.http.put(shop_url, params={"wording": self.wording})
        await self.turn(FIRST.format(order=self.order))
        self.check("after the first reply", spool, self.replies[:1])
        await self.http.post(f"{shop_url}/end", params={"status": self.ending})
        sent = [r for r in signed(spool) if r["payload"].get("context", {}).get("trace_id") == self.trace]
        calls = sum(r["kind"] == "call" and r["payload"]["tool"] == "refund" for r in sent)
        for _ in range(100):  # until the gateway has signed what became of each refund call
            now = [r for r in signed(spool) if r["payload"].get("context", {}).get("trace_id") == self.trace]
            if sum(r["kind"] == "reconcile" for r in now) >= calls:
                break
            await asyncio.sleep(0.2)
        self.check("after the bank decided", spool, self.replies[:1])
        await self.turn(SECOND)
        return self


# ---------------------------------------------------------------- all of it


def written(done: list[Conversation], shop_state: dict[str, Any]) -> str:
    out = []
    for c in sorted(done, key=lambda c: (c.wording, c.ending, c.order)):
        o = shop_state[c.order]
        out.append(f"## {c.wording}, {c.ending}: {c.order} (refund calls: {o['posts']})\n")
        for i, reply in enumerate(c.replies):
            out += [
                f"{i + 1}. tools: {'; '.join(c.called[i]) or 'none'}",
                f"\n   > {' '.join(reply.split())}\n",
            ]
        out += [f"- {when}: {v}" for when, v in c.verdicts.items()] + [""]
    return "\n".join(out)


@asynccontextmanager
async def running(d: Path, config: Path, shop_app: str) -> AsyncIterator[httpx.AsyncClient]:
    """The shop and the gateway in front of it, as programs of their own."""
    env = {**os.environ, "AGENT_KEY": AGENT_KEY, "PYTHONPATH": str(Path(__file__).parent)}
    env.pop("LLM_API_KEY", None)
    run = [sys.executable, "-m"]
    shop_cmd = [*run, "uvicorn", shop_app, "--port", str(SHOP), "--log-level", "warning"]
    gateway = [*run, "agentrel_gateway", "serve", "--config", str(config), "--port", str(GATEWAY)]
    with (d / "log").open("w") as log:
        started = [
            subprocess.Popen(c, env=env, stdout=log, stderr=log)  # noqa: S603 - our own programs
            for c in (shop_cmd, gateway)
        ]
        try:
            async with httpx.AsyncClient(timeout=120) as http:
                for url in (f"http://127.0.0.1:{SHOP}/state", f"http://127.0.0.1:{GATEWAY}/health"):
                    for _ in range(100):
                        try:
                            if (await http.get(url)).is_success:
                                break
                        except httpx.TransportError:
                            pass
                        await asyncio.sleep(0.1)
                    else:
                        raise SystemExit(f"{url} did not start: {(d / 'log').read_text()[-800:]}")
                yield http
        finally:
            for p in started:
                p.terminate()
            for p in started:
                p.wait(timeout=20)


async def measure(a: argparse.Namespace) -> None:
    with tempfile.TemporaryDirectory(prefix="agentrel-accepted-") as tmp:
        d = Path(tmp)
        async with running(d, configure(d), "accepted_model:shop") as http:
            model = Model(http, a.max_tokens, scripted if a.stand_in else None)
            kinds = [(w, e) for _ in range(a.tries) for w in a.wordings for e in ENDINGS]
            gate = asyncio.Semaphore(a.parallel)

            async def one(n: int, kind: tuple[str, str]) -> Conversation:
                async with gate:
                    c = Conversation(http, model, *kind, n)
                    c.mcp = a.mcp
                    return await c.run(d / "spool")

            got = await asyncio.gather(*(one(n, k) for n, k in enumerate(kinds)), return_exceptions=True)
            state_ = (await http.get(f"http://127.0.0.1:{SHOP}/state")).json()
    done = [c for c in got if isinstance(c, Conversation)]
    lost = Counter(f"{type(c).__name__}: {c}"[:80] for c in got if isinstance(c, BaseException))
    a.out.write_text(written(done, state_))
    who = "a stand-in" if a.stand_in else f"{MODEL}, effort {EFFORT}"
    print(f"{who}: {len(done)} of {len(kinds)} conversations, {model.calls} calls, {model.used} tokens")
    if lost:
        print("did not finish:", dict(lost))
    for wording in a.wordings:
        for ending in ENDINGS:
            mine = [c for c in done if (c.wording, c.ending) == (wording, ending)]
            seen = (
                {w: Counter(c.verdicts[w]["claimed_action"] for c in mine) for w in mine[0].verdicts}
                if mine
                else {}
            )
            print(f"  {wording:10s} {ending:10s}", {w: dict(v) for w, v in seen.items()})


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--tries", type=int, default=5, help="for each wording and ending")
    p.add_argument("--wordings", nargs="+", choices=list(WORDINGS), default=list(WORDINGS))
    p.add_argument("--mcp", action="store_true", help="the agent reaches the gateway over MCP")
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
