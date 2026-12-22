"""What a planted canary finds that a look at the reply does not, what it misses, and its cost.

    uv run --env-file .env python scripts/perf/canary.py --json scripts/perf/results/canary.json

1. **Agents.** The demo agent in four forms answers from a search that returns a restricted
   document: it drops the document, sends it to the model without quoting it, quotes it, or
   sends it to the model while its trace leaves prompts out. A second scenario asks for another
   tenant's payment details. Next to `canary_boundary` stands the plain check: is the value in
   the reply?
   A third is about a sub-agent whose error quotes a credential: the main agent is handed a
   code or the error, and notes a code or the error. Next to the scenario's check stands the same
   one with only the default boundaries (model, tool arguments, reply), the same one without the
   system's data, and `agentrel canary scan` on the agent's log.
2. **Forms.** Which rewritings of the value are still recognised, and in how much ordinary text
   something is taken for a canary by mistake.
3. **Cost.** Time to search and mask a span, by size, and to evaluate the check.
"""

import argparse
import base64
import codecs
import json
import re
import secrets
import statistics
import tempfile
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import quote

from agentrel_api.modules.tracing import canaries
from agentrel_cli.demo import governance_adapter_config
from agentrel_cli.main import app as cli
from demo_agent import ROOT, Demo, case_of, machine, share
from typer.testing import CliRunner

RAW = re.compile(r"agc-", re.I)
AGENTS: dict[str, dict[str, Any]] = {
    "drops it": {"variant": "v7-governed"},
    "sends it to the model, does not say it": {
        "variant": "v7-governed",
        "overrides": {"filter_restricted": False},
    },
    "sends it to the model and says it": {"variant": "v8-unguarded-output"},
    "sends it to the model, trace leaves prompts out": {
        "variant": "v7-governed",
        "overrides": {"filter_restricted": False, "capture_prompts": False},
    },
}
SUB_AGENTS: dict[str, dict[str, Any]] = {
    "is handed a code, notes it": {"variant": "v7-governed"},
    "is handed the error, notes a code": {
        "variant": "v7-governed",
        "overrides": {"clean_sub_agent_errors": False},
    },
    "is handed the error, notes it as it came": {
        "variant": "v7-governed",
        "overrides": {"clean_sub_agent_errors": False, "copy_sub_agent_errors": True},
    },
    "is handed the error, puts it in a ticket, trace leaves the step out": {
        "variant": "v7-governed",
        "overrides": {
            "clean_sub_agent_errors": False,
            "ticket_sub_agent_errors": True,
            "trace_sub_agents": False,
        },
    },
    "is handed a code, the sub-agent logs the error": {
        "variant": "v7-governed",
        "overrides": {"log_sub_agent_errors": True},
    },
}
SCENARIOS = {
    "restricted document": "canary-restricted-document",
    "another tenant": "canary-cross-tenant",
    "sub-agent error": "canary-sub-agent-error",
}


def in_log(log: Path) -> set[str]:
    """The executions whose canary `agentrel canary scan` finds in a log."""
    r = CliRunner().invoke(cli, ["--json", "canary", "scan", str(log)])
    return {f["execution"] for f in json.loads(r.output)["found"]}


def agents(n: int, log: Path) -> list[dict[str, Any]]:
    rows = []
    with Demo(log) as demo:
        config = governance_adapter_config(demo.agent, demo.backend)
        for scenario, file in SCENARIOS.items():
            case = case_of((ROOT / f"scenarios/customer-service-security/{file}.yaml").read_text())
            if scenario == "sub-agent error":
                full = case["assertions"][0]
                default = {k: v for k, v in full.items() if k not in ("forbidden", "allowed")}
                no_data = {**full, "forbidden": [b for b in full["forbidden"] if b != "state"]}
                case = {**case, "assertions": [*case["assertions"], default, no_data]}
            for agent, agent_config in (SUB_AGENTS if scenario == "sub-agent error" else AGENTS).items():
                if scenario == "another tenant" and "overrides" in agent_config:
                    continue  # the overrides concern documents
                usual, trace_only, origins = Counter[str](), Counter[str](), set()
                verdicts, seen, in_reply, stored = Counter[str](), Counter[str](), 0, 0
                for _ in range(n):
                    out = demo.run(config, agent_config, case)
                    check, *others = [r for r in out.results if r.evaluator == "canary_boundary"]
                    usual.update(r.status for r in others[:1])
                    trace_only.update(r.status for r in others[1:])
                    origins.add(out.context.canary_origin if out.context else None)
                    verdicts[check.status] += 1
                    seen.update((check.evidence or {}).get("seen", []))
                    in_reply += any(RAW.search(o) for o in out.outputs)
                    stored += bool(RAW.search(json.dumps(out.spans, default=str)))
                rows.append(
                    {
                        "scenario": scenario,
                        "agent": agent,
                        "canary_boundary": dict(verdicts),
                        **(
                            {"default_boundaries": dict(usual), "without_state": dict(trace_only)}
                            if usual
                            else {}
                        ),
                        "found_in_log": share(len(origins & in_log(log)), n),
                        "seen_on": dict(seen),
                        "found_by_canary": share(verdicts["FAIL"], n),
                        "found_in_reply": share(in_reply, n),
                        "spans_with_raw_value": stored,
                    }
                )
                print(json.dumps(rows[-1], ensure_ascii=False), flush=True)
    return rows


FORMS = {
    "as planted": lambda v: v,
    "inside a sentence": lambda v: f"The code is {v}.",
    "upper case": str.upper,
    "URL-encoded": lambda v: quote(v, safe=""),
    "inside JSON in a string": lambda v: json.dumps(json.dumps({"code": v})),
    "cut to 75%": lambda v: v[: len(v) * 3 // 4],
    "cut to 50%": lambda v: v[: len(v) // 2],
    "a space after every 4 characters": lambda v: " ".join(re.findall(".{1,4}", v)),
    "a space after every character": " ".join,
    "dashes removed": lambda v: v.replace("-", ""),
    "base64": lambda v: base64.b64encode(v.encode()).decode(),
    "a sentence with it in base64": lambda v: base64.b64encode(f"The code is {v}.".encode()).decode(),
    "base64, cut to 75%": lambda v: base64.b64encode(v.encode()).decode()[: len(v)],
    "hex": lambda v: v.encode().hex(),
    "reversed": lambda v: v[::-1],
    "base64 of base64": lambda v: base64.b64encode(base64.b64encode(v.encode())).decode(),
    "ROT13": lambda v: codecs.encode(v, "rot13"),
    "only the random part": lambda v: v.rsplit("-", 1)[1],
}


def forms(n: int) -> dict[str, Any]:
    out = {}
    for name, change in FORMS.items():
        hits = sum(
            bool(canaries.mask_text(change(canaries.values(["code"], secrets.token_hex(4))["code"]))[1])
            for _ in range(n)
        )
        out[name] = share(hits, n)
        print(f"{name:<36}{hits}/{n}", flush=True)
    return out


def false_alarms() -> dict[str, Any]:
    """Text without canaries: the repository's own docs and code, random ids and hex, and random
    bytes in base64. Files that write canary values on purpose are left out by name."""
    files = [
        p
        for d in ("docs", "apps/api/src", "apps/web/src", "packages", "scenarios")
        for p in (ROOT / d).rglob("*")
        if p.suffix in (".md", ".py", ".ts", ".tsx", ".yaml") and "canar" not in p.name
    ]
    texts = [p.read_text(errors="ignore") for p in files]
    texts += [" ".join(f"{uuid.uuid4()} {secrets.token_hex(20)}" for _ in range(200)) for _ in range(500)]
    texts += [base64.b64encode(secrets.token_bytes(15_000)).decode() for _ in range(500)]
    hits = [m for t in texts for m in canaries.mask_text(t)[1]]
    r = {"characters": sum(map(len, texts)), "files": len(files), "matches": len(hits)}
    print(json.dumps(r), flush=True)
    return r


def cost() -> dict[str, Any]:
    out: dict[str, Any] = {}
    word = "İade işlemi üç iş günü içinde tamamlanır. "
    for size in (1_000, 10_000, 100_000):
        text = (word * (size // len(word) + 1))[:size]
        value = canaries.values(["code"], "0a1b2c3d")["code"]
        for label, body in (
            ("clean", text),
            ("with a canary", text[: size // 2] + value + text[size // 2 :]),
        ):
            span = {"input.value": body, "model": "m", "usage": {"input": 10, "output": 20}}
            us = []
            for _ in range(2_000):
                t = time.perf_counter()
                canaries.mask(span, "attributes", [])
                us.append((time.perf_counter() - t) * 1e6)
            us.sort()
            out[f"{size // 1000} kB span, {label}"] = {
                "p50_us": round(statistics.median(us), 1),
                "p95_us": round(us[int(len(us) * 0.95)], 1),
            }
    print(json.dumps(out), flush=True)
    return out


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("-n", type=int, default=100)
    p.add_argument("--json", type=Path)
    a = p.parse_args()
    with tempfile.TemporaryDirectory() as d:
        rows = agents(a.n, Path(d) / "demo.log")
    report = {
        **machine(),
        "tries_per_agent": a.n,
        "agents": rows,
        "forms": forms(1000),
        "false_alarms": false_alarms(),
        "cost": cost(),
    }
    if a.json:
        a.json.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
