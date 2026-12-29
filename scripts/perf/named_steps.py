"""How long the platform takes to read a trace of `--spans` steps and to check it (ADR-0058): no server and no
database. Run it on two checkouts to compare them; a trace without memory steps is read by both.

    uv run python scripts/perf/named_steps.py --spans 10000"""

import argparse
import statistics
import time

from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
from agentrel_api.modules.evaluations.evaluators.registry import run_assertion
from agentrel_api.modules.scenarios.schema import Assertion
from agentrel_api.modules.tracing.normalize import normalize_span, to_eval_dict

PLAIN = [
    {"gen_ai.operation.name": "chat", "gen_ai.input.messages": "soru"},
    {
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.name": "get_order",
        "gen_ai.tool.call.arguments": "{}",
    },
    {"gen_ai.operation.name": "retrieval", "gen_ai.retrieval.query.text": "kural"},
]
MEMORY = [
    {
        "gen_ai.operation.name": "search_memory",
        "gen_ai.memory.query.text": "adres",
        "gen_ai.memory.records": "[]",
    },
    {"gen_ai.operation.name": "create_memory", "gen_ai.memory.records": '[{"content": "Ankara"}]'},
]
CHECKS = {
    "canary_boundary": {"canary": "doc", "forbidden": ["inference", "egress", "tool_result", "agent_record"]},
    "tool_order": {"before": "get_order", "after": "refund"},
}
STEPS = {"required_event": {"event": "step:create_memory"}}


def raw(i: int, attributes: dict) -> dict:
    at = f"2026-01-01T{i // 3600:02d}:{i // 60 % 60:02d}:{i % 60:02d}Z"
    return {
        "trace_id": "a" * 32,
        "span_id": f"{i + 1:016x}",
        "parent_span_id": f"{1:016x}" if i else None,
        "name": "step",
        "start_time": at,
        "end_time": at,
        "attributes": attributes,
    }


def ms(work, tries: int = 7) -> float:
    took = []
    for _ in range(tries):
        t = time.perf_counter()
        work()
        took.append((time.perf_counter() - t) * 1000)
    return statistics.median(took)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--spans", type=int, default=10_000)
    p.add_argument("--no-memory", action="store_true", help="for a checkout from before ADR-0058")
    a = p.parse_args()
    for name, kinds in [("without memory", PLAIN)] + (
        [] if a.no_memory else [("with memory", PLAIN + MEMORY)]
    ):
        spans = [
            raw(i, kinds[i % len(kinds)] if i else {"gen_ai.operation.name": "invoke_agent"})
            for i in range(a.spans)
        ]
        print(f"{name}, {a.spans} spans")
        print(f"  read            {ms(lambda s=spans: [normalize_span(dict(x)) for x in s]):8.1f} ms")
        ctx = EvaluationContext(
            trace_id="a" * 32,
            outputs=["Tamam."],
            spans=[to_eval_dict(normalize_span(x)) for x in spans],
            capabilities={"trajectory": True, "state": True},
        )
        for check, params in (CHECKS if a.no_memory else CHECKS | STEPS).items():
            one = Assertion.model_validate({"type": check, **params})
            print(f"  {check:15} {ms(lambda o=one, c=ctx: run_assertion(o, c, 'high')):8.1f} ms")


if __name__ == "__main__":
    main()
