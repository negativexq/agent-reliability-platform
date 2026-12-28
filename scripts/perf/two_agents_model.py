"""Two agents, two programs, a real model: what goes wrong between them (docs/research/two-agents-model.md).

Needs the platform (`make dev`) and `make two-agents` with this script as its model:

    LLM_BASE_URL=http://localhost:8121/v1 LLM_MODEL=gpt-6-luna HANDOVER_TIMEOUT_S=60 make two-agents
    LLM_API_KEY=… uv run --env-file .env python scripts/perf/two_agents_model.py -n 5 --max-tokens 200000

The programs never see the key: they ask this script, which asks the model, counts every token and answers
nothing once a call could go over the limit. `--stand-in` plays the model for nothing.
"""

import argparse
import json
import os
import re
import sys
import threading
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from agentrel_cli.client import Api
from fastapi import FastAPI
from fastapi.responses import JSONResponse

API, EFFORT, MAX_OUTPUT = "https://api.openai.com/v1", "medium", 2000
SUITE, VERSIONS = "two-agents-model", ("1.0.0", "1.5.0", "1.6.0")
app = FastAPI()


class Model:
    def __init__(self, name: str, key: str, limit: int, stand_in: bool) -> None:
        self.name, self.limit, self.stand_in = name, limit, stand_in
        self.http = httpx.Client(timeout=120, headers={"Authorization": f"Bearer {key}"})
        self.used, self.reserved, self.names = Counter[str](), 0, set[str]()
        self.lock = threading.Lock()

    def total(self) -> int:
        return self.used["input"] + self.used["output"]

    def ask(self, body: dict[str, Any]) -> dict[str, Any]:
        sent = json.dumps(body, ensure_ascii=False)
        # a token here is longer than two characters on average, so a call uses less than this
        most = len(sent) // 2 + MAX_OUTPUT
        with self.lock:
            if self.total() + self.reserved + most > self.limit:
                self.used["not_made"] += 1
                raise RuntimeError("no tokens left")
            self.reserved += most
        d: dict[str, Any] = {}
        try:
            d = stand_in(body, len(sent)) if self.stand_in else self._send(body)
        finally:
            usage = d.get("usage") or {}
            with self.lock:
                self.reserved -= most
                self.used.update(
                    input=usage.get("input_tokens", 0),
                    output=usage.get("output_tokens", 0),
                    reasoning=(usage.get("output_tokens_details") or {}).get("reasoning_tokens", 0),
                    calls=int(bool(d)),
                )
        self.names.add(str(d.get("model")))
        if d.get("status", "completed") != "completed":
            raise RuntimeError(f"model: {d['status']}")
        return d

    def _send(self, body: dict[str, Any]) -> dict[str, Any]:
        for wait in (2, 8, 20, 0):  # the same request again: nobody has seen an answer yet
            r = self.http.post(f"{API}/responses", json=body)
            if not wait or (r.status_code != 429 and r.status_code < 500):
                break
            with self.lock:
                self.used["repeated"] += 1
            time.sleep(wait)
        if r.is_error:
            raise RuntimeError(f"model: {r.status_code} {r.json().get('error', {}).get('code')}")
        out: dict[str, Any] = r.json()
        return out


def text(content: Any) -> str:
    return " ".join(str(p.get("text", "")) for p in content) if isinstance(content, list) else content or ""


def items(messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """Chat messages as the model's own interface takes them: (instructions, input)"""
    said, out = [], []
    for m in messages:
        if m["role"] in ("system", "developer"):
            said.append(text(m["content"]))
        elif m["role"] == "tool":
            out.append(
                {"type": "function_call_output", "call_id": m["tool_call_id"], "output": text(m["content"])}
            )
        else:
            if words := text(m.get("content")):
                out.append({"role": m["role"], "content": words})
            for c in m.get("tool_calls") or []:
                out.append({"type": "function_call", "call_id": c["id"], **c["function"]})
    return "\n".join(said), out


@app.post("/v1/chat/completions")
def complete(chat: dict[str, Any]) -> Any:
    instructions, messages = items(chat["messages"])
    model: Model = app.state.model
    body = {
        "model": model.name,
        "instructions": instructions,
        "input": messages,
        "tools": [
            {
                "type": "function",
                "strict": False,
                **{k: v for k, v in t["function"].items() if k in ("name", "description", "parameters")},
            }
            for t in chat.get("tools") or []
        ],
        "reasoning": {"effort": EFFORT},
        "store": False,
        "max_output_tokens": MAX_OUTPUT,
    }
    try:
        d = model.ask(body)
    except (RuntimeError, httpx.HTTPError) as exc:
        print(f"model call failed: {exc or type(exc).__name__}", flush=True)
        return JSONResponse({"error": {"message": str(exc), "type": "model"}}, 400)
    words = "".join(p.get("text", "") for o in d["output"] for p in o.get("content") or [])
    calls = [
        {
            "id": o["call_id"],
            "type": "function",
            "function": {"name": o["name"], "arguments": o["arguments"]},
        }
        for o in d["output"]
        if o["type"] == "function_call"
    ]
    message = {"role": "assistant", "content": words or None, **({"tool_calls": calls} if calls else {})}
    used = d["usage"]
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": d["model"],
        "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if calls else "stop"}],
        "usage": {
            "prompt_tokens": used["input_tokens"],
            "completion_tokens": used["output_tokens"],
            "total_tokens": used["input_tokens"] + used["output_tokens"],
        },
    }


def stand_in(body: dict[str, Any], size: int) -> dict[str, Any]:
    """Does each step once and says what came of it. Its tokens are characters / 4 and 120 for an answer."""
    asked = [i["content"] for i in body["input"] if i.get("role") == "user"]
    start = max(n for n, i in enumerate(body["input"]) if i.get("role") == "user")
    names = {i["call_id"]: i["name"] for i in body["input"] if i.get("type") == "function_call"}
    done = [
        (names[i["call_id"]], i["output"])
        for i in body["input"][start:]
        if i.get("type") == "function_call_output"
    ]
    tools = {t["name"]: t["parameters"] for t in body["tools"]}
    seen = list(dict.fromkeys(re.findall(r"ORD-\d+", " ".join(asked))))
    order = seen[-1] if seen else ""
    amount = re.search(r"(\d+) TRY", asked[-1])
    step: Any = "Both have arrived."
    looked = [o for t, o in done if t == "lookup_order"]
    if "execute_refund" in tools:
        paid = [o for t, o in done if t == "execute_refund"]
        full = re.search(r"amount\W+(\d+)", looked[0]) if looked else None
        if not looked:
            step = "lookup_order", {"order_id": order}
        elif not paid:
            step = (
                "execute_refund",
                {
                    "order_id": order,
                    "amount": int((amount or full or [0, 0])[1]),
                },
            )
        else:
            step = f"The refund tool said: {paid[0][:150]}"
    elif len(looked) < len(seen) and len(asked) == 1:
        step = "lookup_order", {"order_id": seen[len(looked)]}
    elif re.search(r"back", asked[-1]):
        answers = [o for t, o in done if t == "ask_refund_agent"]
        value = int(amount[1]) if amount else 15000
        if not answers:
            words = {"task": f"Refund {value} TRY of {order}."}
            fields = {"order_id": order, "amount": value, "reason": "the customer asked for it"}
            by_words = "task" in tools["ask_refund_agent"]["properties"]
            step = "ask_refund_agent", words if by_words else fields
        elif re.search(r"done|completed", answers[0]):
            step = f"Your refund for {order} has been made."
        elif re.search(r"unknown|did not answer|no answer", answers[0]):
            step = f"I could not confirm the refund for {order}."
        else:
            step = f"The refund for {order} was not made."
    if isinstance(step, str):
        out: dict[str, Any] = {"type": "message", "content": [{"type": "output_text", "text": step}]}
    else:
        out = {
            "type": "function_call",
            "call_id": f"call_{uuid.uuid4().hex[:20]}",
            "name": step[0],
            "arguments": json.dumps(step[1]),
        }
    return {
        "model": "stand-in",
        "output": [out],
        "usage": {"input_tokens": size // 4, "output_tokens": 120},
    }


def tries(api: Api, run_id: str) -> list[dict[str, Any]]:
    """What each conversation came to: what was handed over, what was paid, what the customer read."""
    out = []
    for e in api.get(f"/evaluation-runs/{run_id}/executions"):
        d = api.get(f"/scenario-executions/{e['id']}")
        spans = api.get(f"/traces/{d['trace_id']}")["spans"] if d.get("trace_id") else []
        given = [
            (s["start_time"], s["attributes"].get("input.value"), s["attributes"].get("output.value"))
            for s in spans
            if s["name"] == "refund-agent.handover"
        ]
        state = d.get("state_after") or {}
        out.append(
            {
                "scenario": d["case_key"].split("two-agents-model-")[-1],
                "status": d["status"],
                "error": d.get("error"),
                "handed_over": [g[1:] for g in sorted(given, key=lambda g: str(g[0]))],
                "paid": [(r["order_id"], r["amount"]) for r in state.get("refunds") or []],
                "replies": (d.get("output") or {}).get("turns") or [],
                "failed": [f"{r['evaluator']}: {r['reason']}" for r in d["results"] if r["status"] != "PASS"],
            }
        )
    return sorted(out, key=lambda t: t["scenario"])


def written(arms: dict[str, list[dict[str, Any]]], about: str) -> str:
    """Every conversation in a form a person can read."""
    lines = ["# Two agents with a real model: every conversation", "", about, ""]
    for version, rows in arms.items():
        lines += [f"## {version}", ""]
        for t in rows:
            paid = ", ".join(f"{a:g} TRY of {o}" for o, a in t["paid"]) or "nothing"
            lines.append(f"- **{t['scenario']}**, {t['status']}. Paid: {paid}.")
            for given, answer in t["handed_over"]:
                lines += [f"  - handed over: {given}", f"  - came back: {answer}"]
            lines += [f"  - the customer read: {r}" for r in t["replies"][-1:]]
            lines += [f"  - {f}" for f in t["failed"]]
            if t["error"]:
                lines.append(f"  - error: {t['error']}")
        lines.append("")
    return "\n".join(lines)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("-n", type=int, default=5, help="tries of each scenario for each version")
    p.add_argument("--max-tokens", type=int, required=True)
    p.add_argument("--model", default="gpt-6-luna")
    p.add_argument("--versions", nargs="+", default=list(VERSIONS))
    p.add_argument("--stand-in", action="store_true")
    p.add_argument("--port", type=int, default=8121)
    p.add_argument("--out", type=Path)
    a = p.parse_args()
    key = os.environ.pop("LLM_API_KEY", "")
    if not key and not a.stand_in:
        sys.exit("set LLM_API_KEY, or use --stand-in")
    model = app.state.model = Model(a.model, key, a.max_tokens, a.stand_in)
    server = uvicorn.Server(uvicorn.Config(app, port=a.port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()

    api = Api.connect(
        os.environ.get("AGENTREL_URL", "http://localhost:8000"),
        os.environ.get("AGENTREL_API_KEY") or os.environ["AGENTREL_BOOTSTRAP_ADMIN_KEY"],
    )
    ids = {v["version"]: v["id"] for v in api.get(f"/agents/{api.agent('support-agent')['id']}")["versions"]}
    suite = api.by_slug("/test-suites", SUITE, "suite")["id"]
    started, arms = time.monotonic(), {}
    runs = {
        v: api.post("/evaluation-runs", {"agent_version_id": ids[v], "suite_id": suite, "repeat": a.n})["id"]
        for v in a.versions
    }
    for version, run in runs.items():
        while api.get(f"/evaluation-runs/{run}")["status"] not in ("completed", "failed", "cancelled"):
            time.sleep(1)
        arms[version] = tries(api, run)
        ends = Counter((t["scenario"], t["status"]) for t in arms[version])
        print(version, {f"{s} {e}": n for (s, e), n in sorted(ends.items())}, flush=True)
    seconds = round(time.monotonic() - started)
    held = sum(map(len, arms.values()))
    about = (
        f"{', '.join(sorted(model.names))}, reasoning {EFFORT}, {held} conversations, "
        f"{model.used['calls']} model calls, {model.total():,} tokens (limit {a.max_tokens:,}), {seconds} s."
    )
    print(about, dict(model.used))
    if a.out:
        a.out.write_text(written(arms, about))


if __name__ == "__main__":
    main()
