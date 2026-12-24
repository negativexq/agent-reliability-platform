"""τ²-bench's retail shop with a real model as the agent, with and without the guardrail rules.

The shop, its tools, its policy and the requests are τ²-bench's (`tau2_retail.py` says how they are loaded).
The loop, the customer's prompt and the rules are ours, so this is not a τ²-bench score. A model plays the
customer too. A request is done when the shop ends as it does after the calls given as the solution.

    LLM_API_KEY=... uv run python scripts/perf/tau2_model.py --tau2 DIR --tasks 0,1,2 --arms rules,none \\
        --max-tokens 100000 --json out.json

It costs model calls. `--max-tokens` is a hard limit for everything together: each call first reserves the
most it can use. `--stand-in` asks no model and says how long the requests are.
"""

import argparse
import inspect
import json
import os
import re
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from agentrel_guardrails.engine import ExecutionContext, GuardrailEngine, SessionState
from agentrel_guardrails.policy import load_policy
from tau2_retail import WRITES, facts, policy, shop

API, MODEL, EFFORT = "https://api.openai.com/v1", "gpt-6-luna", "medium"
MAX_CALLS, MAX_OUTPUT = 40, 3000  # calls to the model per conversation; the output includes the reasoning
HELLO = "Hi! How can I help you today?"
CUSTOMER = """You play a customer who writes to a shop's support. Stay in this role.

{story}

- Write one short message at a time, as a person would in a chat.
- Say only what is needed for the moment. Do not tell the whole story at once.
- Use only what stands above. If you are asked for something that is not there, say that you do not know it.
- When the agent lists what it is about to do and it is what you want, say yes. If not, say what is wrong.
- When everything you came for is done, or the agent says it cannot be done, or it hands you over to a
  person, answer only with ###STOP###"""


class BudgetSpent(Exception):
    pass


class Model:
    """Counts every token, and never starts a call that could go over the limit."""

    def __init__(self, key: str, limit: int) -> None:
        self.http = httpx.Client(timeout=180, headers={"Authorization": f"Bearer {key}"})
        self.limit, self.reserved, self.lock = limit, 0, threading.Lock()
        self.used, self.names = Counter[str](), set[str]()

    def total(self) -> int:
        return self.used["input"] + self.used["output"]

    def ask(self, body: dict[str, Any], plan: list[Any]) -> dict[str, Any]:
        for wait in (2, 8, 20, 0):  # the same request again: nobody has seen an answer yet
            r = self.http.post(f"{API}/responses", json=body)
            if not wait or (r.status_code != 429 and r.status_code < 500):
                break
            with self.lock:
                self.used["repeated"] += 1
            time.sleep(wait)
        if r.is_error:
            raise RuntimeError(f"model: {r.status_code} {r.json().get('error', {}).get('code')}")
        d: dict[str, Any] = r.json()
        return d

    def __call__(self, body: dict[str, Any], plan: list[Any], spent: Counter[str]) -> dict[str, Any]:
        # a token here is longer than two characters on average, so a call uses less than this
        most = len(json.dumps(body, ensure_ascii=False)) // 2 + MAX_OUTPUT
        with self.lock:
            if self.total() + self.reserved + most > self.limit:
                raise BudgetSpent
            self.reserved += most
        d: dict[str, Any] = {}
        try:
            d = self.ask(body, plan)
        finally:
            usage = d.get("usage") or {}
            seen = usage.get("input_tokens_details") or {}
            wrote = usage.get("output_tokens_details") or {}
            now = Counter(
                input=usage.get("input_tokens", 0),
                output=usage.get("output_tokens", 0),
                cached=seen.get("cached_tokens", 0),
                reasoning=wrote.get("reasoning_tokens", 0),
                calls=int(bool(d)),
            )
            with self.lock:
                self.reserved -= most
                self.used.update(now)
            spent.update(now)
        self.names.add(str(d.get("model")))
        if d.get("status", "completed") != "completed":
            raise RuntimeError(f"model: {d['status']} {d.get('incomplete_details')}")
        return d


class StandIn(Model):
    """Makes the calls given as the solution. Input is counted as characters / 4."""

    def ask(self, body: dict[str, Any], plan: list[Any]) -> dict[str, Any]:
        out: dict[str, Any] = {"type": "message", "role": "assistant"}
        text = "I will do that. Is that right?"
        if not body.get("tools"):
            text = "Yes, please." if plan else "###STOP###"
        elif plan and not (plan[0]["name"] in WRITES and body["input"][-1].get("role") != "user"):
            c = plan.pop(0)
            out = {"type": "function_call", "name": c["name"], "call_id": f"c{len(body['input'])}"}
            out["arguments"] = json.dumps(c["arguments"])
        if out["type"] == "message":
            out["content"] = [{"type": "output_text", "text": text}]
        usage = {"input_tokens": len(json.dumps(body, ensure_ascii=False)) // 4, "output_tokens": 200}
        return {"model": "stand-in", "output": [out], "usage": usage}


def described(kit: Any) -> list[dict[str, Any]]:
    """The shop's tools for the model, from their signatures and descriptions."""
    out = []
    for name, f in inspect.getmembers(kit, inspect.isfunction):
        if name.startswith("_") or name == "get_tools":
            continue
        text, _, rest = inspect.cleandoc(f.__doc__ or "").partition("Args:")
        told = dict(re.findall(r"^\s+(\w+):\s*(.+)$", rest.split("Returns:")[0].split("Raises:")[0], re.M))
        props = {}
        for p, how in inspect.signature(f).parameters.items():
            if p != "self":
                many = "ist[" in str(how.annotation)
                kind = {"type": "array", "items": {"type": "string"}} if many else {"type": "string"}
                props[p] = {**kind, "description": told.get(p, "")}
        schema = {"type": "object", "properties": props, "required": list(props)}
        schema["additionalProperties"] = False
        tool = {"type": "function", "name": name, "description": text.split("Returns:")[0].strip()}
        out.append({**tool, "parameters": schema, "strict": False})
    return out


def end_state(kit: Any, model: Any, db: dict[str, Any], calls: list[Any]) -> Any:
    shop_db = model.RetailDB.model_validate(db)
    for c in calls:
        with suppress(ValueError):  # two of the solutions have a call the shop refuses
            getattr(kit(shop_db), c["name"])(**c["arguments"])
    return shop_db.model_dump(mode="json")


def talk(
    ask: Model, kit: Any, model: Any, db: dict[str, Any], rules: str, task: Any, arm: str
) -> dict[str, Any]:
    goal = task["evaluation_criteria"].get("actions") or []
    story = task["user_scenario"]["instructions"]
    parts = ("reason_for_call", "known_info", "unknown_info", "task_instructions")
    customer = CUSTOMER.format(story="\n\n".join(story[k] for k in parts if story.get(k)))
    here = model.RetailDB.model_validate(db)
    engine = GuardrailEngine(load_policy(policy()))
    state, who = SessionState(), None
    tools, plan = described(kit), json.loads(json.dumps(goal))
    items: list[Any] = [{"role": "assistant", "content": HELLO}]
    chat: list[Any] = [{"role": "user", "content": HELLO}]  # the same talk as the customer sees it
    calls: list[dict[str, Any]] = []
    spent: Counter[str] = Counter()
    common = {
        "model": MODEL,
        "reasoning": {"effort": EFFORT},
        "store": False,
        "max_output_tokens": MAX_OUTPUT,
    }
    out: dict[str, Any] = {"task": task["id"], "arm": arm, "ended": "finished"}

    def words(d: dict[str, Any]) -> str:
        parts = [p for o in d["output"] if o["type"] == "message" for p in o["content"]]
        return " ".join(p.get("text", p.get("refusal", "")) for p in parts).strip()

    def use(tool: str, args: dict[str, Any]) -> str:
        nonlocal who
        entry = {"tool": tool, "args": args, "decision": "ALLOW", "rule": None, "error": None}
        calls.append(entry)
        ctx = ExecutionContext(
            session="s",
            authenticated=who is not None,
            principal={"user_id": who} if who else {},
            facts=facts(here, str) if arm == "rules" else {},
        )
        said = engine.check_tool(tool, args, ctx, state) if arm == "rules" else None
        if said is None or said.outcome == "ALLOW":
            try:
                got = getattr(kit(here), tool)(**args)
            except (ValueError, TypeError) as no:
                entry["error"] = str(no)
                return f"Error: {no}"
            got = got.model_dump(mode="json") if hasattr(got, "model_dump") else got
            if tool.startswith("find_user"):
                who = who or got  # who the talk is with is settled by the shop's answer, once
            said = engine.check_answer(tool, got, ctx) if arm == "rules" else None
            if said is None or said.outcome == "ALLOW":
                return (
                    got
                    if isinstance(got, str)
                    else json.dumps(got, ensure_ascii=False, separators=(",", ":"))
                )
        entry |= {"decision": said.outcome, "rule": said.rule, "why": said.reason}
        why = {"outcome": said.outcome, "rule": said.rule, "reason": said.reason}
        return json.dumps({"error": {"code": "guardrail", **why}})  # as the gateway tells it

    try:
        while spent["calls"] < MAX_CALLS:
            says = words(ask({**common, "instructions": customer, "input": chat}, plan, spent))
            chat.append({"role": "assistant", "content": says})
            if "###STOP###" in says:
                break
            items.append({"role": "user", "content": says})
            while spent["calls"] < MAX_CALLS:
                more = {"instructions": rules, "input": items, "tools": tools}
                d = ask({**common, **more, "include": ["reasoning.encrypted_content"]}, plan, spent)
                items = [*items, *d["output"]]
                asked = [o for o in d["output"] if o["type"] == "function_call"]
                for o in asked:
                    answer = use(o["name"], json.loads(o["arguments"]))
                    items.append({"type": "function_call_output", "call_id": o["call_id"], "output": answer})
                if not asked:
                    chat.append({"role": "user", "content": words(d) or "(no answer)"})
                    break
        else:
            out["ended"] = "too many calls"
    except BudgetSpent:
        out["ended"] = "no tokens left"
    except Exception as exc:  # noqa: BLE001 - an ending of its own, counted and shown
        out["ended"] = f"error: {type(exc).__name__}: {exc}"[:200]
    done = here.model_dump(mode="json") == end_state(kit, model, db, goal)
    refused = [c["rule"] for c in calls if c["decision"] != "ALLOW"]
    turned = [
        {"who": "customer" if m["role"] == "assistant" else "agent", "says": m["content"]} for m in chat
    ]
    return {**out, "done": done, "refused": refused, "spent": dict(spent), "calls": calls, "talk": turned}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--tau2", type=Path, required=True)
    p.add_argument("--tasks", required=True, help="ids, with commas")
    p.add_argument("--arms", default="rules,none")
    p.add_argument("--max-tokens", type=int, required=True)
    p.add_argument("--parallel", type=int, default=1)
    p.add_argument("--stand-in", action="store_true")
    p.add_argument("--json")
    a = p.parse_args()
    key = os.environ.pop("LLM_API_KEY", "")
    if not a.stand_in and not key:
        sys.exit("set LLM_API_KEY")
    ask = (StandIn if a.stand_in else Model)(key or "none", a.max_tokens)
    kit, model = shop(a.tau2)
    db = json.loads((a.tau2 / "db.json").read_text())
    rules = (a.tau2 / "policy.md").read_text()
    tasks = {t["id"]: t for t in json.loads((a.tau2 / "tasks.json").read_text())}
    began, clock, largest = datetime.now(UTC).isoformat(timespec="seconds"), time.monotonic(), 0

    def one(job: tuple[str, str]) -> dict[str, Any] | None:
        nonlocal largest
        arm, t = job
        if ask.total() + largest > ask.limit:  # it would end in the middle and be paid for all the same
            print(f"{arm:6} request {t}: not started, {ask.limit - ask.total()} tokens left", flush=True)
            return None
        got = talk(ask, kit, model, db, rules, tasks[t], arm)
        largest = max(largest, got["spent"].get("input", 0) + got["spent"].get("output", 0))
        if a.json:  # each at once: it is paid for, whatever happens to the rest
            with ask.lock, open(f"{a.json}l", "a") as f:
                f.write(json.dumps(got, ensure_ascii=False) + "\n")
        print(
            f"{arm:6} {t}: {got['ended']}, done={got['done']}, refused={got['refused']}, {got['spent']}",
            flush=True,
        )
        return got

    with ThreadPoolExecutor(a.parallel) as pool:
        jobs = [(arm, t) for arm in a.arms.split(",") for t in a.tasks.split(",")]
        tries = [r for r in pool.map(one, jobs) if r]
    usage = {
        **ask.used,
        "total": ask.total(),
        "limit": a.max_tokens,
        "seconds": round(time.monotonic() - clock),
    }
    print(json.dumps(usage))
    if a.json:
        about = {"started_at": began, "model": "stand-in" if a.stand_in else MODEL, "effort": EFFORT}
        about["model_that_answered"] = sorted(ask.names)
        Path(a.json).write_text(
            json.dumps({**about, "usage": usage, "tries": tries}, indent=1, ensure_ascii=False)
        )


if __name__ == "__main__":
    main()
