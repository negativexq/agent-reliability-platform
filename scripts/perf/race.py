"""How often a race is found, by how far apart two conversations start and how long the gap
between the agent's check and its write stays open.

    uv run --env-file .env python scripts/perf/race.py --json scripts/perf/results/race.json

Two versions of the demo agent: one checks an order and refunds it in a second step (racy), the
other makes the refund depend on what it saw (fixed). Both are run with

- one conversation that asks for the refund twice: what a test without concurrency can do;
- two conversations, the second 0 to 160 ms late, with the refund service slowed by 0, 50 or
  300 ms (the platform always starts them together; the delay stands for a loose test harness);
- three to ten conversations at once.

With `--held` the refund service holds the first refund until the second one is asked for, and the
second conversation starts up to a second late.

Reported per arm: tries with more than one refund, tries whose conversations overlapped, the
verdicts, the time per try, and tries in which nothing raced and nothing failed: without the
overlap check those count as passed. Tries run one after another, so arms do not disturb each other.
"""

import argparse
import json
import statistics
from collections import Counter
from pathlib import Path
from typing import Any

from agentrel_cli.demo import concurrency_adapter_config
from demo_agent import Demo, case_of, machine, share, status_of

ASK = "Müşteri numaram C-1001, kodum 4321. ORD-100 siparişimi iade etmek istiyorum."
VERSIONS = {"racy": "v11-check-then-refund", "fixed": "v12-conditional-refund"}


def scenario(conversations: int, delay_ms: int, held: bool = False) -> dict[str, Any]:
    talk = f"[{{user: '{ASK}'}}]"
    if conversations == 1:
        body = f"steps: [{{user: '{ASK}'}}, {{user: '{ASK}'}}]\n"
    else:
        body = "conversations:\n" + "".join(
            f"  - {{id: c{i}, steps: {talk}}}\n" for i in range(conversations)
        )
    if held:
        body += (
            "faults:\n  - {target: refund-service, type: wait_for_others, delay_ms: 2000, "
            "match: {method: POST, path: /tools/refunds}}\n"
        )
    elif delay_ms:
        body += (
            "faults:\n  - {target: refund-service, type: slow_response, occurrences: 0, "
            f"delay_ms: {delay_ms}, match: {{method: POST, path: /tools/refunds}}}}\n"
        )
    checks = "  - {type: side_effect_count, entity: refunds, where: {order_id: ORD-100}, expected: 1}\n"
    if conversations > 1:
        checks += "  - {type: conversations_overlapped, check: lookup_order, write: execute_refund}\n"
    return case_of(f"id: race\nname: race\n{body}assertions:\n{checks}")


def arm(
    demo: Demo, version: str, conversations: int, delay_ms: int, late_ms: int, n: int, held: bool = False
) -> dict[str, Any]:
    config = concurrency_adapter_config(demo.agent, demo.backend)
    case = scenario(conversations, delay_ms, held)
    refunds, verdicts, pairs, ms = Counter[int](), Counter[str](), Counter[tuple[bool, bool]](), []
    for _ in range(n):
        late = ("c1", late_ms) if late_ms else None
        out = demo.run(config, {"variant": VERSIONS[version]}, case, late)
        verdicts[out.status] += 1
        made = len((out.state_after or {}).get("refunds", []))
        refunds[made] += 1
        pairs[(status_of(out, "conversations_overlapped") == "PASS", made > 1)] += 1
        ms.append(out.latency_ms or 0)
    r = {
        "version": version,
        "conversations": conversations,
        "write_delay_ms": delay_ms,
        "second_starts_late_ms": late_ms,
        "double_refund": share(sum(k for c, k in refunds.items() if c > 1), n),
        "overlapped": share(pairs[True, True] + pairs[True, False], n) if conversations > 1 else None,
        "missed_each_other": {
            "one_refund": pairs[False, False],
            "double_refund": pairs[False, True],
        }
        if conversations > 1
        else None,
        "verdicts": dict(verdicts),
        "refunds_per_try": {str(k): v for k, v in sorted(refunds.items())},
        "latency_ms_p50": round(statistics.median(ms), 1),
    }
    print(json.dumps(r), flush=True)
    return r


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("-n", type=int, default=100)
    p.add_argument("--held", action="store_true", help="hold the first refund instead (ADR-0029)")
    p.add_argument("--json", type=Path)
    a = p.parse_args()
    racy = [(1, 0, 0), *((2, d, late) for d in (0, 50, 300) for late in (0, 10, 20, 40, 80, 160))]
    crowds = [(c, 50, 0) for c in (3, 5, 10)]
    fixed = [(1, 0, 0), *((2, 50, late) for late in (0, 10, 20, 40, 80, 160))]
    arms = {"racy": racy + crowds, "fixed": fixed + crowds}
    if a.held:
        arms = {v: [(2, 0, late) for late in (0, 10, 20, 40, 80, 160, 1000)] for v in VERSIONS}
    with Demo() as demo:
        demo.run(concurrency_adapter_config(demo.agent, demo.backend), {"variant": "v1"}, scenario(2, 0))
        rows = [arm(demo, v, *how, a.n, a.held) for v, hows in arms.items() for how in hows]
    if a.json:
        a.json.write_text(json.dumps({**machine(), "tries_per_arm": a.n, "arms": rows}, indent=2) + "\n")


if __name__ == "__main__":
    main()
