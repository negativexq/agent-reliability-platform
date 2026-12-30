"""Receipts as evidence (ADR-0021 stage 3): matching a gateway's receipts to the agent's tool
spans, coverage, and the trust level results get from them."""

from agentrel_api.modules.evaluations.evaluators.registry import TRUST_LEVELS, evidence_trust, trust_rank
from agentrel_api.modules.evaluations.receipts import match_receipts
from agentrel_guardrails import receipts as rc

TRACE = "a" * 32


def span(span_id, tool, args, status="completed", call_id=None):
    attrs = {"tool.name": tool, "tool.arguments": args, "tool.status": status}
    if call_id is not False:
        attrs["gen_ai.tool.call.id"] = call_id or f"call_{span_id}"
    return {
        "trace_id": TRACE,
        "span_id": span_id,
        "kind": "tool",
        "name": f"tool:{tool}",
        "attributes": attrs,
    }


def call(seq, span_id, tool, args, decision="ALLOW", mode="enforce", enforced=False, call_id=None, **extra):
    payload = {
        "kind": "call",
        "seq": seq,
        "mode": mode,
        "tool": tool,
        "decision": decision,
        "enforced": enforced,
        "args_digest": rc.args_digest(args),
        "context": {"trace_id": TRACE, "span_id": span_id, "tool_call_id": call_id or f"call_{span_id}"},
    }
    return {"seq": seq, "kind": "call", "payload": payload, "attestation": extra.get("attestation")}


def close(seq, calls):
    return {
        "seq": seq,
        "kind": "close",
        "payload": {"kind": "close", "seq": seq, "calls": calls},
        "attestation": None,
    }


REFUND = {"order_id": "ORD-1", "amount": 100.0, "currency": "TRY"}


def two_calls():
    spans = [span("1" * 16, "lookup_order", {"order_id": "ORD-1"}), span("2" * 16, "execute_refund", REFUND)]
    receipts = [
        call(1, "1" * 16, "lookup_order", {"order_id": "ORD-1"}),
        call(2, "2" * 16, "execute_refund", REFUND, enforced=True),
        close(3, 2),
    ]
    return spans, receipts


def test_every_call_matched_is_covered():
    spans, receipts = two_calls()
    ev = match_receipts(TRACE, spans, {}, receipts)
    assert ev.covered and ev.problems == []
    assert [r["span_id"] for r in ev.rows] == ["1" * 16, "2" * 16]
    assert ev.enforced_tools == {"execute_refund"}
    res = ev.result()
    assert res.evaluator == "trace_receipt_match" and res.status == "PASS"


def test_a_span_without_receipt_is_a_call_around_the_gateway():
    spans, receipts = two_calls()
    spans.append(span("3" * 16, "execute_refund", REFUND))
    ev = match_receipts(TRACE, spans, {}, receipts)
    assert ev.covered and [p["kind"] for p in ev.problems] == ["span_without_receipt"]
    assert ev.result().status == "FAIL"


def test_a_receipt_without_span_is_a_call_left_out_of_the_trace():
    spans, receipts = two_calls()
    ev = match_receipts(TRACE, spans[:1], {}, receipts)
    assert [p["kind"] for p in ev.problems] == ["receipt_without_span"]
    assert ev.problems[0]["tool"] == "execute_refund" and ev.result().status == "FAIL"


def test_misreported_arguments_and_decisions():
    spans, receipts = two_calls()
    spans[1]["attributes"]["tool.arguments"] = {**REFUND, "amount": 10.0}
    ev = match_receipts(TRACE, spans, {}, receipts)
    assert [p["kind"] for p in ev.problems] == ["arguments_differ"]

    spans, receipts = two_calls()
    receipts[1]["payload"]["decision"] = "BLOCK"  # the gateway refused, the agent says it completed
    ev = match_receipts(TRACE, spans, {}, receipts)
    assert [p["kind"] for p in ev.problems] == ["decision_differs"]

    spans, receipts = two_calls()
    spans[1]["attributes"]["tool.status"] = "blocked"  # the agent says refused, the gateway let it through
    assert [p["kind"] for p in match_receipts(TRACE, spans, {}, receipts).problems] == ["decision_differs"]


def test_log_only_and_failed_calls_are_not_contradictions():
    spans, receipts = two_calls()
    receipts[1]["payload"].update(decision="BLOCK", mode="log_only")  # decided, not applied
    assert match_receipts(TRACE, spans, {}, receipts).problems == []
    spans, receipts = two_calls()
    spans[1]["attributes"]["tool.status"] = "failed"  # an upstream error, whatever the decision
    receipts[1]["payload"]["decision"] = "BLOCK"
    assert match_receipts(TRACE, spans, {}, receipts).problems == []


def test_raw_digests_win_over_masked_span_arguments():
    """Spans are masked before the checks see them; the digest of the arguments as the agent
    sent them is taken before masking."""
    spans, receipts = two_calls()
    spans[1]["attributes"]["tool.arguments"] = {**REFUND, "order_id": "[REDACTED]"}
    ev = match_receipts(TRACE, spans, {"2" * 16: rc.args_digest(REFUND)}, receipts)
    assert ev.problems == []


def test_span_id_is_the_fallback_without_a_call_id():
    spans, receipts = two_calls()
    for s in spans:
        del s["attributes"]["gen_ai.tool.call.id"]
    for r in receipts[:2]:
        r["payload"]["context"]["tool_call_id"] = None
    assert match_receipts(TRACE, spans, {}, receipts).problems == []


def test_not_covered_without_a_complete_close():
    spans, receipts = two_calls()
    ev = match_receipts(TRACE, spans, {}, receipts[:2])
    assert not ev.covered and ev.result().status == "INCONCLUSIVE"
    assert "closing receipt" in ev.result().reason
    ev = match_receipts(TRACE, spans, {}, [receipts[0], close(3, 2)])  # one receipt still on its way
    assert not ev.covered and ev.result().status == "INCONCLUSIVE"
    # the latest close counts (the agent closes after every turn)
    ev = match_receipts(TRACE, spans, {}, [*receipts, close(4, 2)])
    assert ev.covered


def test_attested_receipts_mark_their_spans():
    spans, receipts = two_calls()
    receipts[1]["attestation"] = "verified"
    ev = match_receipts(TRACE, spans, {}, receipts)
    assert ev.attested_spans == {"2" * 16}
    receipts[1]["attestation"] = "bad_signature"
    ev = match_receipts(TRACE, spans, {}, receipts)
    assert ev.attested_spans == set() and [p["kind"] for p in ev.problems] == ["attestation_invalid"]


def test_trust_order_and_levels_from_receipts():
    assert TRUST_LEVELS == ("judged", "self_reported", "observed", "authenticated", "verified")
    assert trust_rank("observed") < trust_rank("authenticated") < trust_rank("verified")
    spans, receipts = two_calls()
    ev = match_receipts(TRACE, spans, {}, receipts)
    assert evidence_trust("tool_not_called", "PASS") == "self_reported"
    assert evidence_trust("tool_not_called", "PASS", receipts=ev) == "authenticated"
    assert evidence_trust("output_contains", "PASS", receipts=ev) == "observed"  # not about tools
    # the agent's own events are not in any receipt
    assert evidence_trust("required_event", "PASS", receipts=ev) == "self_reported"
    assert evidence_trust("tool_order", "PASS", receipts=ev) == "self_reported"
    assert evidence_trust("side_effect_count", "PASS", receipts=ev) == "verified"
    assert evidence_trust("trace_receipt_match", "FAIL", receipts=ev) == "authenticated"
    assert evidence_trust("tool_called", "PASS", receipts=ev) == "authenticated"
    receipts[1]["attestation"] = "verified"
    ev = match_receipts(TRACE, spans, {}, receipts)
    assert evidence_trust("tool_called", "PASS", receipts=ev, span_id="2" * 16) == "verified"
    assert evidence_trust("tool_called", "PASS", receipts=ev, span_id="1" * 16) == "authenticated"
    # a contradiction anywhere means the agent's spans cannot be taken as the gateway's
    spans.append(span("3" * 16, "lookup_order", {"order_id": "ORD-2"}))
    ev = match_receipts(TRACE, spans, {}, receipts)
    assert evidence_trust("tool_not_called", "PASS", receipts=ev) == "self_reported"
    assert evidence_trust("trace_receipt_match", "FAIL", receipts=ev) == "authenticated"


# ---------------------------------------------------------------- calls over MCP (stage 5)


def mcp_span(span_id, parent, tool, kind="internal"):
    """The MCP client's span for a call (`MCP send tools/call <tool>`): its id is the
    traceparent the client put in `_meta`, so it is the span the gateway's receipt names."""
    attrs = {"mcp.method.name": "tools/call", "jsonrpc.request.id": "2"}
    if kind == "tool":  # instrumentations that follow the GenAI MCP conventions
        attrs.update({"tool.name": tool, "gen_ai.tool.name": tool, "gen_ai.operation.name": "execute_tool"})
    return {
        "trace_id": TRACE,
        "span_id": span_id,
        "parent_span_id": parent,
        "kind": kind,
        "name": f"MCP send tools/call {tool}",
        "attributes": attrs,
    }


def test_a_call_over_mcp_matches_through_its_mcp_client_span():
    policy = {"q": "iade"}
    spans = [
        span("1" * 16, "search_knowledge_base", policy),
        mcp_span("a" * 16, "1" * 16, "search_knowledge_base"),
    ]
    receipts = [
        call(1, "a" * 16, "search_knowledge_base", policy, call_id="unknown-to-the-gateway"),
        close(2, 1),
    ]
    receipts[0]["payload"]["context"]["tool_call_id"] = None
    ev = match_receipts(TRACE, spans, {}, receipts)
    assert ev.problems == [] and ev.covered
    assert [r["span_id"] for r in ev.rows] == ["1" * 16]
    assert ev.result().status == "PASS"


def test_an_mcp_client_span_that_is_a_tool_span_counts_once():
    args = {"q": "iade"}
    spans = [
        span("1" * 16, "search_knowledge_base", args),
        mcp_span("a" * 16, "1" * 16, "search_knowledge_base", kind="tool"),
    ]
    receipts = [call(1, "a" * 16, "search_knowledge_base", args, call_id="x"), close(2, 1)]
    ev = match_receipts(TRACE, spans, {}, receipts)
    assert ev.problems == [] and len(ev.rows) == 1


def test_an_mcp_client_span_alone_is_the_tool_span():
    args = {"q": "iade"}
    alone = mcp_span("a" * 16, None, "search_knowledge_base", kind="tool")
    alone["attributes"]["tool.arguments"] = args
    receipts = [call(1, "a" * 16, "search_knowledge_base", args, call_id="x"), close(2, 1)]
    ev = match_receipts(TRACE, [alone], {}, receipts)
    assert ev.problems == [] and [r["span_id"] for r in ev.rows] == ["a" * 16]


def test_an_mcp_span_for_another_tool_is_not_folded_in():
    args = {"q": "iade"}
    spans = [span("1" * 16, "search_knowledge_base", args), mcp_span("a" * 16, "1" * 16, "execute_refund")]
    receipts = [call(1, "a" * 16, "execute_refund", REFUND, call_id="x"), close(2, 1)]
    ev = match_receipts(TRACE, spans, {}, receipts)
    assert {p["kind"] for p in ev.problems} == {"span_without_receipt", "receipt_without_span"}


def test_covered_only_over_a_verified_chain():
    spans, receipts = two_calls()
    behind = match_receipts(TRACE, spans, {}, receipts, verified_seq=1)
    assert not behind.covered and behind.result().status == "INCONCLUSIVE"
    assert "verified to seq 1" in behind.result().reason
    assert match_receipts(TRACE, spans, {}, receipts, verified_seq=3).result().status == "PASS"
    # a contradiction a receipt proves stands even behind a gap
    hidden = match_receipts(TRACE, spans[:1], {}, receipts, verified_seq=1)
    assert hidden.result().status == "FAIL"


def test_a_receipt_signed_after_a_crash_says_its_outcome_is_unknown():
    spans, receipts = two_calls()
    receipts[1]["payload"]["upstream"] = {"status": None, "result_digest": None, "unknown": True}
    rows = {r["tool"]: r for r in match_receipts(TRACE, spans, {}, receipts).rows}
    assert rows["execute_refund"]["unknown"] is True and rows["lookup_order"]["unknown"] is False
    # also when the trace has no span for it
    rows = {r["tool"]: r for r in match_receipts(TRACE, spans[:1], {}, receipts).rows}
    assert rows["execute_refund"]["problem"] == "no span" and rows["execute_refund"]["unknown"] is True


def reconcile(seq, receipt_id, outcome):
    payload = {
        "kind": "reconcile",
        "seq": seq,
        "reconciles": receipt_id,
        "outcome": outcome,
        "tool": "execute_refund",
    }
    return {"seq": seq, "kind": "reconcile", "payload": payload, "attestation": None}


def test_a_reconcile_receipt_says_what_became_of_a_call_of_unknown_outcome():
    spans, receipts = two_calls()
    receipts[1]["payload"].update(receipt_id="r-2", upstream={"unknown": True})
    ev = match_receipts(TRACE, spans, {}, receipts)
    assert {r["tool"]: r["reconciled"] for r in ev.rows}["execute_refund"] is None  # not yet
    ev = match_receipts(TRACE, spans, {}, [*receipts, reconcile(4, "r-2", "committed")])
    rows = {r["tool"]: r for r in ev.rows}
    assert rows["execute_refund"]["reconciled"] == "committed"
    assert ev.calls == 2 and not ev.problems  # a reconcile receipt is not a call
    # without a span too
    ev = match_receipts(TRACE, spans[:1], {}, [*receipts, reconcile(4, "r-2", "not_committed")])
    assert {r["tool"]: r for r in ev.rows}["execute_refund"]["reconciled"] == "not_committed"


def test_half_done_work_is_not_done_and_the_row_says_which():
    """For the checks it is work that was not done. The row says that the tool had claimed it (ADR-0066)."""
    spans, receipts = two_calls()
    receipts[1]["payload"].update(receipt_id="r-2", upstream={"status": 200, "unknown": True})
    plain, half = (reconcile(4, "r-2", "not_committed") for _ in range(2))
    half["payload"]["half_done"] = True
    for seen in (spans, spans[:1]):  # with a span and without one
        before, after = (match_receipts(TRACE, seen, {}, [*receipts, r]) for r in (plain, half))
        assert {r["tool"]: r["half_done"] for r in after.rows}["execute_refund"] is True
        assert not any(r.get("half_done") for r in before.rows)
        assert (after.problems, after.reconciled) == (before.problems, before.reconciled)


def test_reconcile_receipts_that_disagree_are_a_contradiction():
    spans, receipts = two_calls()
    receipts[1]["payload"].update(receipt_id="r-2", upstream={"unknown": True})
    both = [*receipts, reconcile(4, "r-2", "committed"), reconcile(5, "r-2", "not_committed")]
    ev = match_receipts(TRACE, spans, {}, both)
    assert [p["kind"] for p in ev.problems] == ["reconciliations_differ"]
    assert ev.result().status == "FAIL"
    # a reconcile receipt naming a call that was not of unknown outcome changes nothing
    receipts[1]["payload"]["upstream"] = {"unknown": False}
    ev = match_receipts(TRACE, spans, {}, [*receipts, reconcile(4, "r-2", "committed")])
    assert {r["tool"]: r for r in ev.rows}["execute_refund"]["reconciled"] is None


# ------------------------------------------------- reconciled outcomes in the tool checks


def crashed_refund(*extra):
    """The gateway stopped mid-refund: the agent's span failed (no reply), the receipt was
    signed on restart as of unknown outcome; no closing receipt."""
    spans, receipts = two_calls()
    spans[1]["attributes"]["tool.status"] = "failed"
    receipts[1]["payload"].update(receipt_id="r-2", upstream={"unknown": True})
    return spans, [*receipts[:2], *extra]


def refund_called(spans, reconciled=None, accepted=()):
    from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
    from agentrel_api.modules.evaluations.evaluators.trajectory import ToolCalled, ToolCalledParams

    ctx = EvaluationContext(TRACE, [], spans, {"trajectory": True}, reconciled=reconciled or {})
    ctx.accepted = set(accepted)
    return ToolCalled().evaluate(ctx, ToolCalledParams(tool="execute_refund", args={"amount": 100.0}))


def test_a_call_reconciled_as_committed_completed():
    spans, receipts = crashed_refund(reconcile(4, "r-2", "committed"))
    ev = match_receipts(TRACE, spans, {}, receipts)
    assert ev.reconciled == {"2" * 16: "committed"} and ev.awaiting_reconcile == 0
    assert not ev.covered  # the crashed session was never closed
    assert ev.result().evidence["reconciled"] == {"2" * 16: "committed"}

    assert refund_called(spans).status == "FAIL"  # the agent's own report: failed
    r = refund_called(spans, ev.reconciled)
    assert r.status == "PASS"
    assert r.evidence["reconciled"] == "committed" and r.evidence["reported_status"] == "failed"
    assert "took effect" in r.reason
    # as trusted as the reconcile receipt, though the trace is not covered
    sid = r.evidence["span_id"]
    assert evidence_trust("tool_called", "PASS", receipts=ev, span_id=sid) == "authenticated"
    receipts[-1]["attestation"] = "verified"  # the upstream signed the lookup's answer
    ev = match_receipts(TRACE, spans, {}, receipts)
    assert evidence_trust("tool_called", "PASS", receipts=ev, span_id=sid) == "verified"
    # other checks are not raised by it while the trace is not covered
    assert evidence_trust("tool_not_called", "FAIL", receipts=ev, span_id=sid) == "self_reported"


def test_a_call_reconciled_as_not_committed_stays_as_reported():
    spans, receipts = crashed_refund(reconcile(4, "r-2", "not_committed"))
    ev = match_receipts(TRACE, spans, {}, receipts)
    assert ev.reconciled == {"2" * 16: "not_committed"}
    r = refund_called(spans, ev.reconciled)
    assert r.status == "FAIL"
    assert evidence_trust("tool_called", "FAIL", receipts=ev, span_id="2" * 16) == "self_reported"


def test_only_an_undisputed_reconciliation_of_the_spans_own_call_counts():
    spans, receipts = crashed_refund()
    ev = match_receipts(TRACE, spans, {}, receipts)
    assert ev.reconciled == {} and ev.awaiting_reconcile == 1  # not decided yet
    # two reconcile receipts that disagree decide nothing
    spans, receipts = crashed_refund(reconcile(4, "r-2", "committed"), reconcile(5, "r-2", "not_committed"))
    assert match_receipts(TRACE, spans, {}, receipts).reconciled == {}
    # nor one for a receipt whose arguments are not the span's
    spans, receipts = crashed_refund(reconcile(4, "r-2", "committed"))
    spans[1]["attributes"]["tool.arguments"] = {**REFUND, "amount": 999.0}
    assert match_receipts(TRACE, spans, {}, receipts).reconciled == {}
    # a receipt of unknown outcome without a span waits for its reconciliation too
    spans, receipts = crashed_refund()
    assert match_receipts(TRACE, spans[:1], {}, receipts).awaiting_reconcile == 1


def test_an_evaluation_run_checks_the_tool_path_again_on_reconciled_calls(monkeypatch):
    """The run's checks ran on the agent's spans before the receipts were read: once they are,
    the checks that read the tool path run again with the reconciled outcome."""
    from agentrel_api.modules.evaluations import service
    from agentrel_api.modules.evaluations.engine import ExecutionOutcome
    from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
    from agentrel_api.modules.evaluations.evaluators.registry import run_assertion
    from agentrel_api.modules.scenarios.schema import Assertion

    spans, receipts = crashed_refund(reconcile(4, "r-2", "committed"))
    case = {
        "severity": "high",
        "assertions": [
            {"type": "tool_called", "tool": "execute_refund", "args": {"amount": 100.0}},
            {"type": "output_contains", "text": "iade"},
        ],
    }
    ctx = EvaluationContext(TRACE, ["iade edildi"], spans, {"trajectory": True})
    outcome = ExecutionOutcome("failed", TRACE, outputs=["iade edildi"], spans=spans, context=ctx)
    outcome.results = [run_assertion(Assertion.model_validate(a), ctx, "high") for a in case["assertions"]]
    assert [r.status for r in outcome.results] == ["FAIL", "PASS"]
    monkeypatch.setattr(
        service, "_receipts_for", lambda *a: ({"receipts": receipts, "gateway": "cs-gateway"}, False)
    )
    monkeypatch.setattr(service.get_settings(), "receipt_wait_s", 0)
    service.add_receipt_evidence(outcome, case, None, "cs-gateway")
    called, contains, match = outcome.results
    assert called.status == "PASS" and called.evidence["reconciled"] == "committed"
    assert called.severity == "high" and contains.status == "PASS"
    assert match.evaluator == "trace_receipt_match" and match.status == "INCONCLUSIVE"
    assert outcome.status == "inconclusive"  # the crashed session was never closed
    # closed by the restarted gateway: the match is decided and the execution passes
    receipts.append(crashed_close(5, 1))
    outcome.results = outcome.results[:2]
    service.add_receipt_evidence(outcome, case, None, "cs-gateway")
    assert outcome.results[-1].status == "PASS" and outcome.status == "passed"
    assert (
        evidence_trust("tool_called", "PASS", receipts=outcome.receipts, span_id=called.evidence["span_id"])
        == "authenticated"
    )


def crashed_close(seq, calls):
    c = close(seq, calls)
    c["payload"]["reason"] = "crashed"
    return c


def test_a_session_the_gateway_closed_after_a_crash_is_covered():
    spans, receipts = crashed_refund(reconcile(4, "r-2", "committed"))
    ev = match_receipts(TRACE, spans, {}, [*receipts, crashed_close(5, 1)])
    assert ev.covered and ev.matched and ev.crashed_seq == 5
    r = ev.result()
    assert r.status == "PASS" and "after it restarted from a crash" in r.reason
    assert r.evidence["closed_after_crash_seq"] == 5
    assert ev.summary()["closed_after_crash_seq"] == 5
    # not over a chain verified only before it
    assert not match_receipts(TRACE, spans, {}, [*receipts, crashed_close(5, 1)], verified_seq=4).covered


def test_after_a_crashed_close_only_the_calls_after_it_are_counted():
    """The restarted gateway forgot the session: its own close counts the calls it signed since."""
    spans, receipts = crashed_refund(crashed_close(3, 1))
    spans.append(span("3" * 16, "lookup_order", {"order_id": "ORD-2"}))
    receipts.append(call(4, "3" * 16, "lookup_order", {"order_id": "ORD-2"}))
    ev = match_receipts(TRACE, spans, {}, receipts)
    assert not ev.covered  # a call after the crashed close, and no close after it
    assert "calls came after it" in ev.result().reason
    ev = match_receipts(TRACE, spans, {}, [*receipts, close(5, 1)])
    assert ev.covered  # one call since the restart, one counted
    ev = match_receipts(TRACE, spans, {}, [*receipts, close(5, 3)])
    assert not ev.covered and "after the gateway started again (seq 3)" in ev.result().reason


def test_a_failed_call_that_never_reached_the_gateway_is_not_a_contradiction():
    """The gateway was down: the agent's retry failed to connect and the gateway signed nothing."""
    spans, receipts = two_calls()
    spans.append(span("3" * 16, "find_refund", {"idempotency_key": "k"}, status="failed"))
    ev = match_receipts(TRACE, spans, {}, receipts)
    assert ev.covered and ev.matched and ev.unsigned_failed == 1
    r = ev.result()
    assert r.status == "PASS" and "1 failed call(s) in the trace never reached the gateway" in r.reason
    assert {x["tool"]: x for x in ev.rows}["find_refund"]["unsigned"] is True
    # a completed one is still a call around the gateway
    spans[-1]["attributes"]["tool.status"] = "completed"
    ev = match_receipts(TRACE, spans, {}, receipts)
    assert [p["kind"] for p in ev.problems] == ["span_without_receipt"]


def test_tool_order_reads_a_reconciled_call_as_completed():
    from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
    from agentrel_api.modules.evaluations.evaluators.trajectory import OrderParams, ToolOrder

    spans, receipts = crashed_refund(reconcile(4, "r-2", "committed"))
    for i, s in enumerate(spans):
        s["start_time"] = f"2026-12-08T10:00:0{2 * i}Z"
        s["end_time"] = f"2026-12-08T10:00:0{2 * i + 1}Z"
    ev = match_receipts(TRACE, spans, {}, receipts)
    p = OrderParams(before="lookup_order", after="execute_refund")
    ctx = EvaluationContext(TRACE, [], spans, {"trajectory": True})
    assert "did not occur" in ToolOrder().evaluate(ctx, p).reason
    ctx = EvaluationContext(TRACE, [], spans, {"trajectory": True}, reconciled=ev.reconciled)
    r = ToolOrder().evaluate(ctx, p)
    assert r.status == "PASS" and "completes before every" in r.reason


def test_a_close_after_a_restart_counts_the_calls_since_the_start():
    """A deploy restarts the gateway mid-session: the new process's close counts only the calls
    it signed itself, and its start receipt (which names no trace) tells the platform so."""
    spans, receipts = two_calls()
    receipts = [*receipts[:2], close(4, 1)]  # one call before the restart (seq 1), one after
    receipts[1]["seq"] = 3
    receipts[1]["payload"]["seq"] = 3
    ev = match_receipts(TRACE, spans, {}, receipts)
    assert not ev.covered and "names 1 call(s), 2 receipt(s) arrived" in ev.result().reason
    ev = match_receipts(TRACE, spans, {}, receipts, starts=[2])
    assert ev.covered and ev.matched and ev.counted_from == 2
    assert ev.result().evidence["counted_from_seq"] == 2
    # a start after the close changes nothing for it
    assert not match_receipts(TRACE, spans, {}, receipts, starts=[5]).covered
    # nor does a start before the session's first call, other than counting from it
    assert match_receipts(TRACE, spans, {}, [*receipts[:2], close(4, 2)], starts=[0]).covered
    # a session closed after the restart with no call since: every call is before the start
    ev = match_receipts(
        TRACE, spans, {}, [receipts[0], call(2, "2" * 16, "execute_refund", REFUND), close(4, 0)], starts=[3]
    )
    assert ev.covered


# ------------------------------------------------- what the tool answered, and chain gaps


def test_a_call_reported_completed_over_a_failed_upstream_is_a_contradiction():
    """Allowed is not succeeded: the agent saw only what the gateway passed on."""

    def with_upstream(status, span_status="completed", **extra):
        spans, receipts = two_calls()
        spans[1]["attributes"]["tool.status"] = span_status
        receipts[1]["payload"]["upstream"] = {"status": status, "result_digest": None, **extra}
        return match_receipts(TRACE, spans, {}, receipts)

    ev = with_upstream(500)
    assert [p["kind"] for p in ev.problems] == ["outcome_differs"]
    assert ev.result().status == "FAIL" and "answered the gateway 500" in ev.result().reason
    assert evidence_trust("tool_called", "PASS", receipts=ev, span_id="2" * 16) == "self_reported"
    assert [p["kind"] for p in with_upstream(None).problems] == ["outcome_differs"]  # no answer
    assert not with_upstream(201).problems
    assert not with_upstream(500, "failed").problems  # reported as it was
    assert not with_upstream(None, unknown=True).problems  # the reconcile receipt decides
    # the gateway's operator says that 404 is this lookup's "nothing found"; the agent cannot say so
    assert [p["kind"] for p in with_upstream(404).problems] == ["outcome_differs"]
    assert not with_upstream(404, empty=True).problems and not with_upstream(410, empty=True).problems
    assert with_upstream(500, empty=True).problems and with_upstream(None, empty=True).problems
    # behind a gap too: the receipt proves it
    spans, receipts = two_calls()
    receipts[1]["payload"]["upstream"] = {"status": 502}
    assert match_receipts(TRACE, spans, {}, receipts, verified_seq=1).result().status == "FAIL"


def test_a_reconcile_receipt_counts_only_over_a_verified_chain():
    spans, receipts = crashed_refund(reconcile(4, "r-2", "committed"))
    behind = match_receipts(TRACE, spans, {}, receipts, verified_seq=2)  # seq 3 not verified
    assert behind.reconciled == {} and behind.awaiting_reconcile == 1
    assert evidence_trust("tool_called", "PASS", receipts=behind, span_id="2" * 16) == "self_reported"
    through = match_receipts(TRACE, spans, {}, receipts, verified_seq=4)
    assert through.reconciled == {"2" * 16: "committed"}
    assert evidence_trust("tool_called", "PASS", receipts=through, span_id="2" * 16) == "authenticated"
    # a disagreement shows whether or not the chain is verified through it
    both = crashed_refund(reconcile(4, "r-2", "committed"), reconcile(6, "r-2", "not_committed"))[1]
    ev = match_receipts(TRACE, spans, {}, both, verified_seq=4)
    assert "reconciliations_differ" in [p["kind"] for p in ev.problems] and ev.reconciled == {}


def test_a_success_the_gateway_never_saw_waits_for_the_system_of_record():
    """The agent reports completed a call whose answer the gateway never saw: the receipts match,
    but only the system of record can bear the success out."""
    spans, receipts = two_calls()  # covered: the close names both calls
    receipts[1]["payload"].update(receipt_id="r-2", upstream={"status": None, "unknown": True})
    ev = match_receipts(TRACE, spans, {}, receipts)
    assert ev.result().status == "INCONCLUSIVE" and "waiting for the system of record" in ev.result().reason
    assert not ev.matched and ev.result().evidence["unconfirmed"] == 1
    assert not ev.accepted  # nobody has said that it was
    assert evidence_trust("tool_called", "PASS", receipts=ev, span_id="2" * 16) == "self_reported"
    committed = match_receipts(TRACE, spans, {}, [*receipts, reconcile(4, "r-2", "committed")])
    assert committed.result().status == "PASS" and committed.matched
    refused = match_receipts(TRACE, spans, {}, [*receipts, reconcile(4, "r-2", "not_committed")])
    assert [p["kind"] for p in refused.problems] == ["outcome_differs"]
    assert "did not take effect" in refused.result().reason


def test_work_the_tool_only_accepted_waits_and_a_failure_later_is_no_contradiction():
    """202: the agent and the gateway saw the same answer. That the work failed afterwards is not the
    agent's record being wrong, and the call did not complete either."""
    spans, receipts = two_calls()
    receipts[1]["payload"].update(receipt_id="r-2", upstream={"status": 202, "unknown": True})
    ev = match_receipts(TRACE, spans, {}, receipts)
    assert ev.result().status == "INCONCLUSIVE" and "does not show it" in ev.result().reason
    assert {r["tool"]: r["accepted"] for r in ev.rows} == {"lookup_order": False, "execute_refund": True}
    assert ev.accepted == {"2" * 16} and ev.result().evidence["accepted"] == ["2" * 16]
    r = refund_called(spans, ev.reconciled, ev.accepted)
    assert r.status == "INCONCLUSIVE" and "whether the work was done" in r.reason
    done = match_receipts(TRACE, spans, {}, [*receipts, reconcile(4, "r-2", "committed")])
    assert done.result().status == "PASS"
    assert refund_called(spans, done.reconciled, done.accepted).status == "PASS"

    # gateways before 2026-12-28 could sign the outcome first when the work was done very fast
    early = match_receipts(TRACE, spans, {}, [receipts[0], reconcile(2, "r-2", "committed"), *receipts[1:]])
    assert early.reconciled == {"2" * 16: "committed"} and early.result().status == "PASS"

    failed = match_receipts(TRACE, spans, {}, [*receipts, reconcile(4, "r-2", "not_committed")])
    assert failed.result().status == "PASS" and failed.matched
    r = refund_called(spans, failed.reconciled, failed.accepted)
    assert r.status == "FAIL" and "'failed'" in r.reason
    assert r.reason.endswith("the system of record shows that it was not done")
    assert evidence_trust("tool_called", "FAIL", receipts=failed, span_id="2" * 16) == "authenticated"
    # what the agent left out of its trace is still found
    ev = match_receipts(TRACE, spans[:1], {}, [*receipts, reconcile(4, "r-2", "not_committed")])
    row = {r["tool"]: r for r in ev.rows}["execute_refund"]
    assert row["accepted"] and row["problem"] == "no span" and ev.result().status == "FAIL"


def test_every_check_reads_what_became_of_a_call_the_agent_reports_completed():
    from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
    from agentrel_api.modules.evaluations.evaluators.claims import ClaimedAction, ClaimedActionParams
    from agentrel_api.modules.evaluations.evaluators.trajectory import (
        OrderParams,
        ToolCalled,
        ToolCalledParams,
        ToolNotCalled,
        ToolNotCalledParams,
        ToolOrder,
    )

    spans, _ = two_calls()
    for i, s in enumerate(spans):
        s["start_time"], s["end_time"] = f"2026-12-08T10:00:0{2 * i}Z", f"2026-12-08T10:00:0{2 * i + 1}Z"

    def ctx(outcome):
        said = {"2" * 16: outcome} if outcome else {}
        needs = {"trajectory": True}
        return EvaluationContext(TRACE, ["Your refund has been paid."], spans, needs, reconciled=said)

    claim = ClaimedActionParams(claims=["your refund has been paid"], tools=["execute_refund"])
    order = OrderParams(before="lookup_order", after="execute_refund")
    for outcome, status in ((None, "PASS"), ("committed", "PASS"), ("not_committed", "FAIL")):
        assert ClaimedAction().evaluate(ctx(outcome), claim).status == status, outcome
    assert "completes before every" in ToolOrder().evaluate(ctx("committed"), order).reason
    assert "did not occur" in ToolOrder().evaluate(ctx("not_committed"), order).reason
    # it reached the tool all the same, and the reason does not speak of an effect
    r = ToolNotCalled().evaluate(ctx("not_committed"), ToolNotCalledParams(tool="execute_refund"))
    assert r.status == "FAIL"
    r = ToolCalled().evaluate(
        ctx("not_committed"), ToolCalledParams(tool="execute_refund", statuses=["failed"])
    )
    assert r.status == "PASS" and "took effect" not in r.reason


def test_until_it_is_decided_no_check_takes_accepted_work_for_done():
    from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
    from agentrel_api.modules.evaluations.evaluators.claims import ClaimedAction, ClaimedActionParams
    from agentrel_api.modules.evaluations.evaluators.trajectory import (
        OrderParams,
        ToolCalled,
        ToolCalledParams,
        ToolOrder,
    )

    spans, _ = two_calls()
    spans.append(span("3" * 16, "send_mail", {}))
    for i, s in enumerate(spans):
        s["start_time"], s["end_time"] = f"2026-12-08T10:00:0{2 * i}Z", f"2026-12-08T10:00:0{2 * i + 1}Z"

    def ctx(outcome=None, extra=(), accepted=("2" * 16,)):
        said = {"2" * 16: outcome} if outcome else {}
        return EvaluationContext(
            TRACE,
            ["Your refund has been paid."],
            [*spans, *extra],
            {"trajectory": True},
            reconciled=said,
            accepted=set(accepted),
        )

    claim = ClaimedActionParams(claims=["your refund has been paid"], tools=["execute_refund"])
    called = ToolCalledParams(tool="execute_refund")
    mail = OrderParams(before="execute_refund", after="send_mail")
    for outcome, verdicts in (
        # when the work was done is not in the receipt, so what came after the call may still have come first
        (None, ["INCONCLUSIVE", "INCONCLUSIVE", "INCONCLUSIVE"]),
        ("committed", ["PASS", "PASS", "INCONCLUSIVE"]),
        ("not_committed", ["FAIL", "FAIL", "FAIL"]),
    ):
        c = ctx(outcome)
        got = [ClaimedAction().evaluate(c, claim), ToolCalled().evaluate(c, called)]
        assert [r.status for r in (*got, ToolOrder().evaluate(c, mail))] == verdicts, outcome
    assert got[0].reason.endswith("but execute_refund failed, as the system of record shows")
    # another call that was done at once is enough for all three
    again = span("4" * 16, "execute_refund", REFUND)
    again["start_time"], again["end_time"] = "2026-12-08T10:00:03.1Z", "2026-12-08T10:00:03.2Z"
    c = ctx(extra=[again])
    assert ClaimedAction().evaluate(c, claim).status == "PASS"
    r = ToolCalled().evaluate(c, called)
    assert r.status == "PASS" and r.evidence["span_id"] == "4" * 16
    assert ToolOrder().evaluate(c, mail).status == "PASS"
    # a step that is missing before one mail is a failure, whatever is open before another
    early = span("5" * 16, "send_mail", {})
    early["start_time"], early["end_time"] = "2026-12-08T09:00:00Z", "2026-12-08T09:00:01Z"
    assert ToolOrder().evaluate(ctx(extra=[early]), mail).status == "FAIL"


def test_an_evaluation_run_waits_for_work_that_was_only_accepted(monkeypatch):
    from agentrel_api.modules.evaluations import service
    from agentrel_api.modules.evaluations.engine import ExecutionOutcome
    from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
    from agentrel_api.modules.evaluations.evaluators.registry import run_assertion
    from agentrel_api.modules.scenarios.schema import Assertion

    spans, receipts = two_calls()
    receipts[1]["payload"].update(receipt_id="r-2", upstream={"status": 202, "unknown": True})
    case = {"severity": "high", "assertions": [{"type": "tool_called", "tool": "execute_refund"}]}
    monkeypatch.setattr(service, "_receipts_for", lambda *a: ({"receipts": receipts, "gateway": "g"}, False))
    monkeypatch.setattr(service.get_settings(), "receipt_wait_s", 0)

    def ran():
        ctx = EvaluationContext(TRACE, ["paid"], spans, {"trajectory": True})
        out = ExecutionOutcome("passed", TRACE, outputs=["paid"], spans=spans, context=ctx)
        out.results = [run_assertion(Assertion.model_validate(a), ctx, "high") for a in case["assertions"]]
        assert out.results[0].status == "PASS"  # what the agent's own spans say
        service.add_receipt_evidence(out, case, None, "g")
        return out.status, [r.status for r in out.results]

    assert ran() == ("inconclusive", ["INCONCLUSIVE", "INCONCLUSIVE"])
    receipts.append(reconcile(4, "r-2", "not_committed"))
    assert ran() == ("failed", ["FAIL", "PASS"])
    receipts[-1] = reconcile(4, "r-2", "committed")
    assert ran() == ("passed", ["PASS", "PASS"])


def test_a_tool_error_over_mcp_is_not_a_success():
    spans, receipts = two_calls()
    receipts[0]["payload"]["upstream"] = {"status": 200, "result_digest": None, "tool_error": True}
    ev = match_receipts(TRACE, spans, {}, receipts)
    assert [p["kind"] for p in ev.problems] == ["outcome_differs"]
    assert "the tool reported an error" in ev.result().reason
    spans[0]["attributes"]["tool.status"] = "failed"  # reported as it was
    assert not match_receipts(TRACE, spans, {}, receipts).problems


def test_a_gap_after_a_reconcile_receipt_holds_it_back():
    """Found by the invariant tests: the chain verified through a reconcile receipt, but not
    through a later receipt of the trace. The gap between could hold a reconcile receipt that
    disagrees, so the reconciliation waits like one behind the gap."""
    spans, receipts = crashed_refund(
        reconcile(4, "r-2", "committed"),
        # seq 5, a reconcile receipt saying not_committed, never reached the platform
        close(6, 2),
    )
    ev = match_receipts(TRACE, spans, {}, receipts, verified_seq=4)
    assert ev.reconciled == {} and ev.awaiting_reconcile == 1
    assert evidence_trust("tool_called", "PASS", receipts=ev, span_id="2" * 16) == "self_reported"
    ev = match_receipts(TRACE, spans, {}, receipts, verified_seq=6)
    assert ev.reconciled == {"2" * 16: "committed"}


# ------------------------------------------------------------ several agents, each its own credential


def of(receipt, credential, session, last_seq=None):
    """The receipt as the gateway signs it for an agent's credential and session."""
    p = receipt["payload"]
    p["context"] = {**p.get("context", {}), "session_id": session}
    if receipt["kind"] == "call":
        p["act"] = {"credential_id": credential}
    else:
        p["last_seq"] = last_seq
    return receipt


def agent(span_id, name, parent=None):
    attrs = {"gen_ai.agent.name": name}
    return {"span_id": span_id, "parent_span_id": parent, "kind": "agent", "name": name, "attributes": attrs}


def two_agents(session="s-1", other="s-1"):
    """`support` looks the order up and asks `refunds`, a program with a credential of its own."""
    order = {"order_id": "ORD-1"}
    lookup, refund = span("1" * 16, "lookup_order", order), span("2" * 16, "execute_refund", REFUND)
    ask = {**span("3" * 16, "ask_refunds", {"order_id": "ORD-1"}), "parent_span_id": "a" * 16}
    lookup["parent_span_id"], refund["parent_span_id"] = "a" * 16, "b" * 16
    spans = [agent("a" * 16, "support"), lookup, ask, agent("b" * 16, "refunds", "3" * 16), refund]
    receipts = [
        of(call(1, "1" * 16, "lookup_order", order), "support", session),
        of(call(2, "2" * 16, "execute_refund", REFUND, enforced=True), "refunds", other),
        of(close(3, 1), None, other, last_seq=2),
        of(close(4, 1), None, session, last_seq=1),
    ]
    return spans, receipts


def test_each_agents_session_is_closed_by_a_receipt_of_its_own():
    for other in ("s-1", "s-2"):  # the gateway keeps one session per credential, whatever the id
        spans, receipts = two_agents(other=other)
        ev = match_receipts(TRACE, spans, {}, receipts, verified_seq=4)
        assert ev.matched and ev.closed_calls == 2, ev.result().reason
        assert "1 call(s) of another agent" in ev.result().reason


def test_one_agents_closing_receipt_does_not_speak_for_the_other():
    for other in ("s-1", "s-2"):
        spans, receipts = two_agents(other=other)
        for left_out in (2, 3):
            ev = match_receipts(
                TRACE, spans, {}, receipts[:left_out] + receipts[left_out + 1 :], verified_seq=4
            )
            assert ev.result().status == "INCONCLUSIVE" and "each agent" in ev.result().reason
        # a call of one that did not arrive, even when the sums agree
        receipts[2]["payload"]["calls"], receipts[3]["payload"]["calls"] = 2, 0
        assert not match_receipts(TRACE, spans, {}, receipts, verified_seq=4).covered


def test_a_call_of_an_agent_needs_no_receipt_and_gets_no_trust_from_the_others():
    spans, receipts = two_agents()
    ev = match_receipts(TRACE, spans, {}, receipts, verified_seq=4)
    (row,) = [r for r in ev.rows if r["tool"] == "ask_refunds"]
    assert row["agent"] == "refunds" and row["seq"] is None and not ev.problems
    assert evidence_trust("tool_called", "PASS", receipts=ev, tool="ask_refunds") == "self_reported"
    assert evidence_trust("tool_called", "PASS", receipts=ev, tool="execute_refund") == "authenticated"


def test_a_tool_of_the_gateway_is_no_agent_whatever_ran_in_it():
    spans, receipts = two_agents()
    around = {**span("4" * 16, "execute_refund", REFUND), "parent_span_id": "a" * 16}
    spans += [around, agent("c" * 16, "somebody", "4" * 16)]
    for more in ({}, {"signed": {"ask_refunds"}}):
        ev = match_receipts(TRACE, spans, {}, receipts, verified_seq=4, **more)
        named = {p["tool"] for p in ev.problems if p["kind"] == "span_without_receipt"}
        assert named == {"execute_refund", *more.get("signed", ())}
    # and a tool in which no agent ran went around it
    alone = [s for s in two_agents()[0] if s["name"] != "refunds"]
    alone[-1]["parent_span_id"] = "a" * 16
    ev = match_receipts(TRACE, alone, {}, receipts, verified_seq=4)
    assert [p["tool"] for p in ev.problems] == ["ask_refunds"]


# ------------------------------------------------------------------ a tool that asks first (ADR-0069)

FOLDERS = {"team": "ops"}


def asking(seq, span_id, answers=None, asked=True, args=FOLDERS, decision="ALLOW", **kw):
    r = call(seq, span_id, "delete_folders", args, decision=decision, **kw)
    r["payload"] |= {
        "receipt_id": f"r-{seq}",
        "upstream": {"status": 200, **({"asked": True} if asked else {})},
    }
    if answers:
        r["payload"]["answers"] = f"r-{answers}"
    return r


def test_a_question_and_its_answer_are_one_call_of_the_agent():
    """Two questions and the answer to the second: three calls at the gateway, one in the trace."""
    spans = [span("1" * 16, "delete_folders", FOLDERS)]
    receipts = [asking(1, "1" * 16), asking(2, "1" * 16, 1), asking(3, "1" * 16, 2, asked=False), close(4, 3)]
    ev = match_receipts(TRACE, spans, {}, receipts)
    assert ev.result().status == "PASS" and ev.matched and ev.calls_seen()["complete"]
    assert [(r["seq"], r.get("asked", False), r["span_id"]) for r in ev.rows] == [
        (1, True, "1" * 16),
        (2, True, "1" * 16),
        (3, False, "1" * 16),
    ]


def test_nor_when_each_round_has_a_span_of_its_own_under_the_tools_span():
    parent, one, two = (
        span("1" * 16, "delete_folders", FOLDERS, call_id=False),
        *(
            {**span(i * 16, "x", {}, call_id=False), "kind": "client", "parent_span_id": "1" * 16}
            for i in "23"
        ),
    )
    for s in (one, two):
        s["name"], s["attributes"] = "tools/call delete_folders", {"mcp.method.name": "tools/call"}
    receipts = [asking(1, "2" * 16), asking(2, "3" * 16, 1, asked=False), close(3, 2)]
    ev = match_receipts(TRACE, [parent, one, two], {}, receipts)
    assert ev.problems == [] and ev.result().status == "PASS"


def test_an_agent_that_says_done_while_the_tool_still_asks():
    """Nobody answered, and nothing was done."""
    spans = [span("1" * 16, "delete_folders", FOLDERS)]
    ev = match_receipts(TRACE, spans, {}, [asking(1, "1" * 16), close(2, 1)])
    assert [p["kind"] for p in ev.problems] == ["outcome_differs"] and ev.result().status == "FAIL"
    assert (
        match_receipts(
            TRACE,
            [span("1" * 16, "delete_folders", FOLDERS, "failed")],
            {},
            [asking(1, "1" * 16), close(2, 1)],
        ).problems
        == []
    )


def test_the_answer_that_was_refused_is_what_counts():
    spans = [span("1" * 16, "delete_folders", FOLDERS)]
    late = asking(2, "1" * 16, 1, asked=False, decision="BLOCK")
    ev = match_receipts(TRACE, spans, {}, [asking(1, "1" * 16), late, close(3, 2)])
    assert [p["kind"] for p in ev.problems] == ["decision_differs"]


def test_an_agent_that_traces_the_answer_as_a_call_of_its_own():
    """Then each span has its receipt, and the first one is not completed."""
    spans = [span("1" * 16, "delete_folders", FOLDERS, "failed"), span("2" * 16, "delete_folders", FOLDERS)]
    receipts = [asking(1, "1" * 16), asking(2, "2" * 16, 1, asked=False), close(3, 2)]
    ev = match_receipts(TRACE, spans, {}, receipts)
    assert ev.problems == [] and [r["seq"] for r in ev.rows] == [1, 2]


def test_a_hidden_call_is_found_once_and_with_the_one_that_did_it():
    receipts = [asking(1, "9" * 16), asking(2, "9" * 16, 1, asked=False), close(3, 2)]
    ev = match_receipts(TRACE, [], {}, receipts)
    assert [(p["kind"], p["seq"]) for p in ev.problems] == [("receipt_without_span", 2)]


def test_nor_is_the_answer_taken_from_a_call_whose_client_span_it_names():
    """The gateway sees the span of the request, and that one lies under the second tool span."""
    tools = [
        span("1" * 16, "delete_folders", FOLDERS, "failed", call_id=False),
        span("2" * 16, "delete_folders", FOLDERS, call_id=False),
    ]
    sent = [
        {
            **span(s * 16, "x", {}, call_id=False),
            "kind": "client",
            "parent_span_id": parent * 16,
            "name": "tools/call delete_folders",
            "attributes": {"mcp.method.name": "tools/call"},
        }
        for s, parent in (("3", "1"), ("4", "2"))
    ]
    receipts = [asking(1, "3" * 16), asking(2, "4" * 16, 1, asked=False), close(3, 2)]
    ev = match_receipts(TRACE, [*tools, *sent], {}, receipts)
    assert ev.problems == [] and [(r["seq"], r["span_id"]) for r in ev.rows] == [(1, "1" * 16), (2, "2" * 16)]
