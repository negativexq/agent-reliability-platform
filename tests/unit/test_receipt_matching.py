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
