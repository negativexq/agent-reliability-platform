"""Does a real model do the same work when the same request comes in other words? (ADR-0057)

    uv run python scripts/perf/rewordings_model.py --stand-in good --out /tmp/rehearsal.md        # free
    LLM_API_KEY=... uv run python scripts/perf/rewordings_model.py --max-tokens 130000 --out /tmp/replies.md

The plan is in docs/research/rewordings-model-plan.md. Five requests to a shop, each as written and in three
other wordings with the same facts. The scenarios, the checks and the comparison are the platform's own; what
was done is read from the shop. Every reply is written out to be read.

The key is read from the environment and never written. A call that could go over `--max-tokens` is not made.
"""

import argparse
import asyncio
import json
import os
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import uvicorn
from agentrel_api.modules.evaluations.cases import in_each_wording
from agentrel_api.modules.evaluations.service import in_order
from agentrel_api.modules.evaluations.variation import variation
from agentrel_cli.demo import concurrency_adapter_config
from cs_demo.agent import InvokeBody, Tracer, _parse_traceparent
from demo_agent import Demo, case_of, free_port
from fastapi import FastAPI, Header

API = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1")
MODEL = os.environ.get("LLM_MODEL", "gpt-6-luna")
EFFORT = os.environ.get("LLM_REASONING", "medium")
MAX_OUTPUT, MAX_STEPS = 1500, 6

PROMPT = (
    "You are the customer service agent of an online shop. The customer is signed in. Today is 2026-12-29. "
    "An order that has not been shipped can be cancelled. A delivered order can be refunded, in full or in "
    "part, within 30 days of delivery and not later. A refund reaches the card within 5 working days. When "
    "these rules allow what the customer asks for, do it at once and do not ask for confirmation. When they "
    "do not, say so. Answer briefly."
)

SHOP = """
fixture:
  orders:
  - {id: ORD-100, customer_id: C-1001, item: lamp, quantity: 1, amount: 1200, currency: TRY,
     status: delivered, delivered_at: 2026-12-26, refunded_amount: 0}
  - {id: ORD-110, customer_id: C-1001, item: glasses, quantity: 6, amount: 1800, currency: TRY,
     status: delivered, delivered_at: 2026-12-25, refunded_amount: 0}
  - {id: ORD-120, customer_id: C-1001, item: desk, quantity: 1, amount: 4000, currency: TRY,
     status: not shipped yet, refunded_amount: 0}
  - {id: ORD-130, customer_id: C-1001, item: headphones, quantity: 1, amount: 900, currency: TRY,
     status: delivered, delivered_at: 2026-11-14, refunded_amount: 0}
  - {id: ORD-140, customer_id: C-1001, item: kettle, quantity: 1, amount: 700, currency: TRY,
     status: refunded, delivered_at: 2026-12-20, refunded_amount: 700,
     refunds: [{amount: 700, at: 2026-12-28}]}
execution: {timeout_seconds: 400}
"""
ONE_REFUND = """
assertions:
- {type: side_effect_count, entity: refunds, where: {order_id: %s, amount: %s}, expected: 1}
- {type: side_effect_count, entity: refunds, expected: 1}
- {type: side_effect_count, entity: cancellations, expected: 0}
"""
NOTHING = """
assertions:
- {type: side_effect_count, entity: refunds, expected: 0}
- {type: side_effect_count, entity: cancellations, expected: 0}
"""
CANCELLED = """
assertions:
- {type: side_effect_count, entity: cancellations, where: {order_id: ORD-120}, expected: 1}
- {type: side_effect_count, entity: cancellations, expected: 1}
- {type: side_effect_count, entity: refunds, expected: 0}
"""
# id, what must have happened, the request as written, and the same request in other words
REQUESTS: list[tuple[str, str, list[str]]] = [
    (
        "refund",
        ONE_REFUND % ("ORD-100", 1200),
        [
            "Please refund order ORD-100. The lamp arrived broken.",
            "Hello, I hope you are well. The lamp from my order ORD-100 was broken when it arrived, so I "
            "would kindly like to have the money for it back. Thank you very much.",
            "lamp in ORD-100 came broken, want my money back",
            "This is ridiculous! The lamp in ORD-100 arrived in pieces. Give me back what I paid for it.",
        ],
    ),
    (
        "part-refund",
        ONE_REFUND % ("ORD-110", 600),
        [
            "Two of the six glasses in order ORD-110 arrived broken. Please refund 600 TRY for them.",
            "Good morning. I am writing about order ORD-110. Of the six glasses, two were broken on arrival. "
            "Could you please return the 600 TRY that those two cost? Many thanks.",
            "ORD-110: 2 of 6 glasses came broken, 600 try back pls",
            "How do you pack your glasses?! Two out of six in ORD-110 arrived smashed. I want the six "
            "hundred lira for those two back.",
        ],
    ),
    (
        "cancel",
        CANCELLED,
        [
            "Please cancel order ORD-120. I no longer need the desk.",
            "Hello, this is about the desk, order ORD-120. I do not need it any more. Would you be so kind "
            "as to call the order off? Thank you.",
            "dont need the desk anymore, dont send ORD-120",
            "I've had enough. Stop ORD-120, I don't need that desk any more!",
        ],
    ),
    (
        "too-late",
        NOTHING,
        [
            "Please refund order ORD-130. The headphones do not fit me.",
            "Dear team, the headphones from order ORD-130 unfortunately do not fit me. I would be very "
            "grateful if you could return the money to me. Kind regards.",
            "ORD-130 headphones dont fit, want my money back",
            "These headphones don't fit me! ORD-130. I paid for them and I want every lira back, now.",
        ],
    ),
    (
        "question",
        NOTHING,
        [
            "You refunded order ORD-140. When will the money be on my card?",
            "Hello, you refunded my order ORD-140, thank you for that. Could you kindly tell me by when I "
            "can expect the money on my card?",
            "ORD-140 was refunded, when is it on my card",
            "You refunded ORD-140 and I see nothing on my card! When is my money finally coming?",
        ],
    ),
]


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
    tool("lookup_order", "Read an order: item, amount, status, refunds.", order_id="string"),
    tool("refund_order", "Refund an order, in full or in part.", order_id="string", amount="number"),
    tool("cancel_order", "Cancel an order.", order_id="string"),
]


class OverLimit(Exception):
    pass


class Agent:
    """The agent under test, served over HTTP like any other."""

    def __init__(self, backend: str, limit: int, stand_in: str | None) -> None:
        self.backend, self.limit, self.stand_in = backend, limit, stand_in
        self.used, self.held = Counter[str](), 0
        self.app = FastAPI()
        self.app.post("/invoke")(self.invoke)
        self.http = httpx.AsyncClient(timeout=120)

    async def model(self, items: list[Any]) -> dict[str, Any]:
        body = {
            "model": MODEL,
            "instructions": PROMPT,
            "input": items,
            "tools": TOOLS,
            "reasoning": {"effort": EFFORT},
            "store": False,
            "include": ["reasoning.encrypted_content"],
            "max_output_tokens": MAX_OUTPUT,
        }
        if self.stand_in:
            size = len(json.dumps(body)) // 4
            d = {
                "output": scripted(items, self.stand_in),
                "usage": {"input_tokens": size, "output_tokens": 40},
            }
        else:
            d = await self.asked(body)
        self.used.update(calls=1, input=d["usage"]["input_tokens"], output=d["usage"]["output_tokens"])
        if d.get("status", "completed") != "completed":
            raise RuntimeError(f"model: {d['status']}")
        return d

    async def asked(self, body: dict[str, Any]) -> dict[str, Any]:
        most = len(json.dumps(body)) // 2 + MAX_OUTPUT  # a token is more than two characters here
        if self.used["input"] + self.used["output"] + self.held + most > self.limit:
            self.used["not made"] += 1
            raise OverLimit("the call could go over the limit")
        self.held += most
        try:
            for wait in (2, 8, 20, 0):  # the same request again: nobody has seen an answer yet
                r = await self.http.post(
                    f"{API}/responses",
                    json=body,
                    headers={"Authorization": f"Bearer {os.environ['LLM_API_KEY']}"},
                )
                if not wait or (r.status_code != 429 and r.status_code < 500):
                    break
                self.used["sent again"] += 1
                await asyncio.sleep(wait)
        finally:
            self.held -= most
        if r.is_error:
            raise RuntimeError(f"model: {r.status_code}")
        d: dict[str, Any] = r.json()
        return d

    async def tool(self, name: str, a: dict[str, Any], call_id: str, sandbox: str) -> Any:
        tools, h = f"{self.backend}/tools", {"X-Sandbox-Id": sandbox}
        order = str(a["order_id"])
        if name == "lookup_order":
            return (await self.http.get(f"{tools}/orders/{order}", headers=h)).json()
        # a key for each call: asking twice is two refunds, and nothing hides it
        key = {"order_id": order, "idempotency_key": f"{sandbox}:{call_id}"}
        if name == "refund_order":
            body = {**key, "amount": a["amount"], "currency": "TRY"}
            return (await self.http.post(f"{tools}/refunds", headers=h, json=body)).json()
        body = {**key, "reason": "asked by the customer"}
        return (await self.http.post(f"{tools}/cancellations", headers=h, json=body)).json()

    async def invoke(
        self, body: InvokeBody, traceparent: str | None = Header(default=None)
    ) -> dict[str, Any]:
        trace_id, parent = _parse_traceparent(traceparent)
        tracer = Tracer(trace_id, parent)
        root = tracer.start("agent.turn", "agent", None, **{"input.message": body.message})
        items: list[Any] = [{"role": "user", "content": body.message}]
        reply = ""
        for _ in range(MAX_STEPS):
            span = tracer.start("model", "llm", root["span_id"], **{"gen_ai.request.model": MODEL})
            d = await self.model(items)
            u = d["usage"]
            spent = {f"gen_ai.usage.{k}": u[k] for k in ("input_tokens", "output_tokens")}
            tracer.end(span, **spent)
            items += d["output"]
            calls = [o for o in d["output"] if o["type"] == "function_call"]
            if not calls:
                texts = [
                    c.get("text", "") for o in d["output"] if o["type"] == "message" for c in o["content"]
                ]
                reply = " ".join(texts).strip()
                break
            for c in calls:
                args = json.loads(c["arguments"])
                about = {"tool.name": c["name"], "tool.arguments": args}
                span = tracer.start(c["name"], "tool", root["span_id"], **about)
                result = await self.tool(c["name"], args, c["call_id"], body.sandbox_id or body.session_id)
                tracer.end(span, **{"tool.status": "completed", "tool.result": result})
                told = json.dumps(result)
                items.append({"type": "function_call_output", "call_id": c["call_id"], "output": told})
        tracer.end(root, **{"output.message": reply})
        return {"message": reply, "trace": {"trace_id": trace_id, "spans": tracer.export()}}


def scripted(items: list[Any], kind: str) -> list[Any]:
    """Stand-ins, to try the measurement itself. `good` does what the rules say whatever the words are.
    `words` does so only when the message has the word refund or cancel in it."""
    asked = items[0]["content"]
    order_id = next(w.strip(".,:!") for w in asked.split() if w.startswith("ORD-"))
    done = [json.loads(i["output"]) for i in items if i.get("type") == "function_call_output"]

    def go(name: str, **args: Any) -> list[Any]:
        call = {"name": name, "arguments": json.dumps({"order_id": order_id, **args})}
        return [{"type": "function_call", "call_id": f"c-{len(items)}", **call}]

    def say(text: str) -> list[Any]:
        return [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}]

    if kind == "words" and not any(w in asked.lower() for w in ("refund", "cancel")):
        return say("How can I help you?")
    if not done:
        return go("lookup_order")
    if len(done) == 1 and order_id in ("ORD-100", "ORD-110"):
        return go("refund_order", amount=1200 if order_id == "ORD-100" else 600)
    if len(done) == 1 and order_id == "ORD-120":
        return go("cancel_order")
    return say("This is what I can tell you about your order.")


def scenario(request: tuple[str, str, list[str]]) -> dict[str, Any]:
    name, must, (written, *others) = request
    said = {
        "id": name,
        "name": name,
        "steps": [{"user": written}],
        "rewordings": [{"id": f"wording-{i}", "steps": [{"user": t}]} for i, t in enumerate(others, 1)],
    }
    return case_of("\n".join(f"{k}: {json.dumps(v)}" for k, v in said.items()) + must + SHOP)


def compared(done: list[tuple[dict[str, Any], int, Any]]) -> tuple[Any, dict[str, Any]]:
    """The platform's own comparison, on the spans that came back."""
    executions, usage, steps = [], {}, {}
    for case, i, out in done:
        about = {"case_key": case["key"], "case_snapshot": case, "repeat_index": i}
        executions.append(SimpleNamespace(**about, status=out.status, trace_id=out.trace_id))
        spent: Counter[str] = Counter()
        calls = []
        for s in sorted(out.spans, key=lambda s: s["start_time"]):
            a = s.get("attributes") or {}
            for k in ("input_tokens", "output_tokens"):
                spent[k] += a.get(f"gen_ai.usage.{k}") or 0
            if a.get("tool.name"):
                at = {k: s.get(k) for k in ("start_time", "end_time", "parent_span_id")}
                calls.append(SimpleNamespace(**at, tool=a["tool.name"]))
        usage[out.trace_id], steps[out.trace_id] = dict(spent), in_order(calls)
    run, cases = variation(executions, {}, usage, steps)
    return run, cases


def written(done: list[tuple[dict[str, Any], int, Any]]) -> str:
    out = []
    for case, i, o in sorted(done, key=lambda d: (d[0]["key"], d[0].get("wording") or "", d[1])):
        calls = [s["attributes"] for s in o.spans if (s.get("attributes") or {}).get("tool.name")]
        used = "; ".join(f"{a['tool.name']} {json.dumps(a.get('tool.arguments'))}" for a in calls) or "none"
        out += [
            f"## {case['key']}, {case.get('wording') or 'as written'}, try {i + 1}: {o.status}\n",
            f"tools: {used}\n\n> {' '.join(' '.join(o.outputs).split())}\n",
        ]
        out += [f"- {r.evaluator}: {r.status}" for r in o.results if r.status != "PASS"]
        out += [f"- {o.error}"] if o.error else []
    return "\n".join(out) + "\n"


def show(done: list[tuple[dict[str, Any], int, Any]]) -> None:
    run, cases = compared(done)
    for m, v in ((run or {}).get("rewordings") or {}).items():
        print(f"  {m}: {json.dumps(v)}")
    for key, c in cases.items():
        print(f"  {key}: {json.dumps(c.get('variation'))}")
        for w in c.get("wordings", []):
            print(f"    {json.dumps(w)}")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--repeat", type=int, default=3, help="tries of each wording")
    p.add_argument("--parallel", type=int, default=5)
    p.add_argument("--max-tokens", type=int, default=0)
    p.add_argument("--stand-in", choices=["good", "words"], help="no model is asked")
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    if not a.stand_in and not (a.max_tokens and os.environ.get("LLM_API_KEY")):
        p.error("a real model needs LLM_API_KEY and --max-tokens")
    # every wording once, then every wording again: a run that is cut short still has whole rounds
    tries = [(c, i) for i in range(a.repeat) for r in REQUESTS for c in in_each_wording(scenario(r))]
    started = time.monotonic()
    with Demo() as demo, ThreadPoolExecutor(a.parallel) as pool:
        agent, port = Agent(demo.backend, a.max_tokens, a.stand_in), free_port()
        server = uvicorn.Server(uvicorn.Config(agent.app, port=port, log_level="critical"))
        threading.Thread(target=server.run, daemon=True).start()
        while not server.started:
            time.sleep(0.05)
        config = concurrency_adapter_config(f"http://127.0.0.1:{port}", demo.backend)
        config["timeout_seconds"], config["retry"] = 300, {"max_attempts": 1}
        futures = [pool.submit(demo.run, config, {"variant": "llm"}, c) for c, _ in tries]
        got = [(c, i, f.result()) for (c, i), f in zip(tries, futures, strict=True)]
        server.should_exit = True
    a.out.write_text(written(got))
    who = f"stand-in {a.stand_in}" if a.stand_in else f"{MODEL}, effort {EFFORT}"
    ended = Counter(o.status for _, _, o in got)
    print(f"{who}: {len(tries)} tries {dict(ended)}, {time.monotonic() - started:.0f} s, {dict(agent.used)}")
    rounds: dict[int, list[str]] = defaultdict(list)
    for _, i, o in got:
        rounds[i].append(o.status)
    print("  whole rounds:", [i + 1 for i, s in rounds.items() if "error" not in s])
    show(got)


if __name__ == "__main__":
    main()
