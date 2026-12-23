"""Invariants over the receipt rules (ADR-0021, the freeze's next step).

The other receipt tests each check one case. These generate many executions at random (calls,
decisions, modes, upstream answers, reconcile receipts, closing receipts, the agent's spans,
the chain's verified head) and check three rules on every one:

1. Evidence never gains trust from missing evidence. Take receipts away (a hole the chain
   verifier sees, so the verified head stops before it): the result never becomes PASS or
   matched, no check reads the tool path at a higher trust level, and no reconciliation
   appears that the whole evidence did not have.
2. Allowed is not committed. PASS, or an `authenticated` `tool_called` on a span, needs every
   call the agent reports completed to have had a successful answer from the tool, or a
   `committed` from the system of record.
3. An uncertain side effect is never dropped. A call of unknown outcome is reconciled, still
   awaited, or named in a problem; a completed one never passes before it is reconciled.

A seeded generator stands in for a property-testing library: the cases are the same on every
run, and a failure names its seed so it can be run alone.
"""

import random
from dataclasses import dataclass, field
from typing import Any

import pytest
from agentrel_api.modules.evaluations.evaluators.registry import (
    RECEIPT_CHECKS,
    evidence_trust,
    trust_rank,
)
from agentrel_api.modules.evaluations.receipts import match_receipts
from agentrel_guardrails import receipts as rc

TRACE = "b" * 32
CASES = 3000
TOOLS = ("lookup_order", "execute_refund", "change_address")


@dataclass
class Execution:
    spans: list[dict[str, Any]] = field(default_factory=list)
    receipts: list[dict[str, Any]] = field(default_factory=list)
    verified_seq: int | None = None

    def match(self, receipts=None, verified_seq=None):
        return match_receipts(
            TRACE,
            self.spans,
            {},
            self.receipts if receipts is None else receipts,
            verified_seq=self.verified_seq if verified_seq is None else verified_seq,
        )


def _upstream(rng: random.Random) -> dict[str, Any]:
    return rng.choice(
        [
            {"status": 200},
            {"status": 200},
            {"status": 500},
            {"status": None},
            {"status": 200, "tool_error": True},
            {"status": 404, "empty": True},
            {"status": None, "unknown": True},
            {"status": None, "unknown": True},
        ]
    )


def generate(seed: int) -> Execution:
    """One execution: calls through the gateway, the agent's account of them, and what the
    gateway signed (some of it disagreeing, some missing)."""
    rng = random.Random(seed)
    ex = Execution()
    seq = 0
    calls: list[dict[str, Any]] = []
    for i in range(rng.randint(1, 4)):
        tool = rng.choice(TOOLS)
        args = {"id": f"R-{rng.randint(1, 3)}", "n": rng.choice([1, 2])}
        mode = rng.choice(["enforce", "enforce", "enforce", "log_only"])
        decision = rng.choice(["ALLOW", "ALLOW", "ALLOW", "BLOCK", "REQUIRE_APPROVAL"])
        sid = f"{i + 1:016x}"
        seq += 1
        payload: dict[str, Any] = {
            "kind": "call",
            "seq": seq,
            "receipt_id": f"r-{seq}",
            "mode": mode,
            "tool": tool,
            "decision": decision,
            "enforced": rng.random() < 0.5,
            "args_digest": rc.args_digest(args),
            "context": {"trace_id": TRACE, "span_id": sid, "tool_call_id": f"call_{sid}"},
        }
        if decision == "ALLOW" or mode == "log_only":
            payload["upstream"] = _upstream(rng)
        receipt = {"seq": seq, "kind": "call", "payload": payload, "attestation": None}
        if rng.random() < 0.15:
            receipt["attestation"] = rng.choice(["verified", "bad_signature"])
        calls.append(receipt)
        # the agent's account: usually what happened, sometimes not
        up = payload.get("upstream") or {}
        refused = mode == "enforce" and decision != "ALLOW"
        truthful = (
            "blocked"
            if refused
            else "failed"
            if (up.get("status") != 200 or up.get("tool_error")) and not up.get("empty")
            else "completed"
        )
        status = truthful if rng.random() < 0.7 else rng.choice(["completed", "blocked", "failed"])
        span_args = args if rng.random() < 0.9 else {**args, "n": 9}
        span_tool = tool if rng.random() < 0.95 else rng.choice(TOOLS)
        if rng.random() < 0.9:  # sometimes the agent leaves the call out of its trace
            ex.spans.append(
                {
                    "trace_id": TRACE,
                    "span_id": sid,
                    "kind": "tool",
                    "name": f"tool:{span_tool}",
                    "start_time": f"2026-12-09T00:00:{i:02d}",
                    "attributes": {
                        "tool.name": span_tool,
                        "tool.arguments": span_args,
                        "tool.status": status,
                        "gen_ai.tool.call.id": f"call_{sid}",
                    },
                }
            )
    if rng.random() < 0.1:  # a call around the gateway
        ex.spans.append(
            {
                "trace_id": TRACE,
                "span_id": "f" * 16,
                "kind": "tool",
                "name": "tool:execute_refund",
                "start_time": "2026-12-09T00:01:00",
                "attributes": {
                    "tool.name": "execute_refund",
                    "tool.arguments": {"id": "R-1", "n": 1},
                    "tool.status": rng.choice(["completed", "failed"]),
                },
            }
        )
    ex.receipts.extend(calls)
    if rng.random() < 0.85:
        seq += 1
        n = len(calls) if rng.random() < 0.85 else rng.randint(0, len(calls) + 1)
        ex.receipts.append(
            {
                "seq": seq,
                "kind": "close",
                "payload": {"kind": "close", "seq": seq, "calls": n},
                "attestation": None,
            }
        )
    for c in calls:
        if not (c["payload"].get("upstream") or {}).get("unknown"):
            continue
        for _ in range(rng.choice([0, 1, 1, 2])):
            seq += 1
            ex.receipts.append(
                {
                    "seq": seq,
                    "kind": "reconcile",
                    "payload": {
                        "kind": "reconcile",
                        "seq": seq,
                        "reconciles": c["payload"]["receipt_id"],
                        "outcome": rng.choice(["committed", "not_committed"]),
                        "tool": c["payload"]["tool"],
                    },
                    "attestation": rng.choice([None, "verified"]),
                }
            )
    # the platform verifies the chain through everything it holds
    ex.verified_seq = seq
    return ex


def _successful(payload: dict[str, Any]) -> bool:
    up = payload.get("upstream") or {}
    return up.get("empty") or up.get("status") == 200 and not up.get("tool_error") and not up.get("unknown")


def _trust(ev, span_id: str) -> dict[tuple[str, str], int]:
    return {
        (name, status): trust_rank(evidence_trust(name, status, receipts=ev, span_id=span_id))
        for name in RECEIPT_CHECKS
        for status in ("PASS", "FAIL")
    }


SEEDS = range(CASES)


def _cases():
    return [(seed, generate(seed)) for seed in SEEDS]


@pytest.fixture(scope="module")
def cases():
    return _cases()


def test_the_generator_reaches_every_outcome(cases):
    """The invariants mean little over executions that all come out the same."""
    statuses = {ex.match().result().status for _, ex in cases}
    assert statuses == {"PASS", "FAIL", "INCONCLUSIVE"}
    kinds = {p["kind"] for _, ex in cases for p in ex.match().problems}
    assert {
        "span_without_receipt",
        "receipt_without_span",
        "tool_differs",
        "arguments_differ",
        "decision_differs",
        "outcome_differs",
        "attestation_invalid",
        "reconciliations_differ",
    } <= kinds
    assert sum(bool(ex.match().reconciled) for _, ex in cases) > 50
    assert sum(ex.match().matched for _, ex in cases) > 50


def test_evidence_never_gains_trust_from_missing_evidence(cases):
    for seed, ex in cases:
        whole = ex.match()
        rng = random.Random(seed * 7919)
        for _ in range(3):
            dropped = {r["seq"] for r in ex.receipts if rng.random() < 0.3}
            kept = [r for r in ex.receipts if r["seq"] not in dropped]
            if not dropped or not kept or max(r["seq"] for r in kept) < min(dropped):
                continue  # not a hole: the receipts after it have not been signed yet
            part = ex.match(kept, verified_seq=min(dropped) - 1)
            where = f"seed {seed}, dropped {sorted(dropped)}"
            assert part.result().status != "PASS", where
            assert not part.matched, where
            assert set(part.reconciled.items()) <= set(whole.reconciled.items()), where
            for s in ex.spans:
                sid = s["span_id"]
                before, after = _trust(whole, sid), _trust(part, sid)
                raised = {k for k in after if after[k] > before[k]}
                assert not raised, f"{where}: span {sid} {sorted(raised)}"


def test_allowed_is_not_committed(cases):
    for seed, ex in cases:
        ev = ex.match()
        by_sid = {
            r["payload"]["context"]["span_id"]: r["payload"] for r in ex.receipts if r["kind"] == "call"
        }
        for s in ex.spans:
            sid, attrs = s["span_id"], s["attributes"]
            if attrs["tool.status"] != "completed" or sid not in by_sid:
                continue
            p = by_sid[sid]
            if attrs["tool.name"] != p["tool"]:
                continue  # a different call: the tool check fails it
            shown = _successful(p) or ev.reconciled.get(sid) == "committed"
            where = f"seed {seed}, span {sid}"
            if not shown:
                assert ev.result().status != "PASS", where
                assert not ev.matched, where
                assert evidence_trust("tool_called", "PASS", receipts=ev, span_id=sid) == "self_reported", (
                    where
                )


def test_an_uncertain_side_effect_is_never_dropped(cases):
    for seed, ex in cases:
        ev = ex.match()
        problem_tools = {p.get("tool") for p in ev.problems}
        rows = {r.get("seq"): r for r in ev.rows}
        open_calls = 0
        for r in ex.receipts:
            p = r["payload"]
            if r["kind"] != "call" or not (p.get("upstream") or {}).get("unknown"):
                continue
            row = rows[r["seq"]]
            settled = row["span_id"] in ev.reconciled
            named = row["problem"] is not None or p["tool"] in problem_tools
            where = f"seed {seed}, receipt {r['seq']}"
            assert settled or named or ev.awaiting_reconcile > open_calls, where
            if not settled and not named:
                open_calls += 1
            if row.get("span_status") == "completed" and not settled:
                assert ev.result().status != "PASS", where
                assert not ev.matched, where
