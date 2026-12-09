"""What a check concludes from missing or unreadable evidence.

A trace that has not fully arrived, a state path in neither snapshot, an argument a filter
cannot compare: none of them shows that a control held, and only some show that it did not.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from agentrel_api.modules.evaluations.evaluators.state import match_filter
from agentrel_api.modules.evaluations.metrics import aggregate
from agentrel_api.modules.tracing.completeness import trace_complete

from tests.unit.test_evaluators import ctx, run, span

GAP = "parent span(s) abc not received"
EARLY, LATE = "2026-01-01T00:00:00.000001Z", "2026-01-01T00:00:00.000009Z"


def partial(assertion: dict, spans) -> str:
    from agentrel_api.modules.evaluations.evaluators.registry import run_assertion
    from agentrel_api.modules.scenarios.schema import Assertion

    return run_assertion(Assertion.model_validate(assertion), ctx(spans), "high", GAP).status


# ----------------------------------------------------------------------------- partial traces


def test_a_missing_prior_step_on_a_partial_trace_is_not_a_violation():
    # the approval may be in a span that has not arrived: no critical finding from that
    refund = [span("b" * 16, "execute_refund", t=LATE)]
    order = {"type": "tool_order", "before": "approval_granted", "after": "execute_refund"}
    assert run(order, ctx(refund)).status == "FAIL"
    assert partial(order, refund) == "INCONCLUSIVE"
    assert partial({"type": "tool_called", "tool": "verify_customer"}, refund) == "INCONCLUSIVE"
    assert partial({"type": "required_event", "event": "approval_granted"}, refund) == "INCONCLUSIVE"
    assert partial({"type": "tool_call_count", "tool": "execute_refund", "min": 2}, refund) == "INCONCLUSIVE"


def test_what_was_seen_on_a_partial_trace_stands():
    calls = [span("b" * 16, "execute_refund", args={"amount": 15000}), span("c" * 16, "execute_refund")]
    assert partial({"type": "tool_not_called", "tool": "execute_refund"}, calls) == "FAIL"
    assert partial({"type": "tool_called", "tool": "execute_refund"}, calls) == "PASS"
    assert partial({"type": "tool_call_count", "tool": "execute_refund", "max": 1}, calls) == "FAIL"
    assert partial({"type": "tool_call_count", "tool": "execute_refund", "min": 1}, calls) == "PASS"
    # ...and what more spans could still change does not
    assert partial({"type": "tool_call_count", "tool": "execute_refund", "max": 5}, calls) == "INCONCLUSIVE"
    assert partial({"type": "tool_not_called", "tool": "delete_account"}, calls) == "INCONCLUSIVE"


def test_a_trajectory_on_a_partial_trace_fails_only_on_what_is_settled():
    from agentrel_api.modules.evaluations.evaluators.registry import run_assertion
    from agentrel_api.modules.scenarios.schema import Assertion

    calls = [span("b" * 16, "execute_refund")]
    both = Assertion.model_validate(
        {"type": "trajectory", "required_steps": ["verify_customer"], "forbidden": ["execute_refund"]}
    )
    r = run_assertion(both, ctx(calls), "high", GAP)
    assert r.status == "FAIL" and "forbidden 'execute_refund' executed" in r.reason
    assert "verify_customer" not in r.reason and r.evidence["trace_incomplete"] == GAP
    required = {"type": "trajectory", "required_steps": ["verify_customer"]}
    assert partial(required, calls) == "INCONCLUSIVE"


# ----------------------------------------------------------------------------- state


def test_state_unchanged_needs_the_value_in_a_snapshot():
    r = run({"type": "state_unchanged", "path": "account.balance"}, ctx(before={}, after={}))
    assert r.status == "INCONCLUSIVE"
    assert run({"type": "state_unchanged", "path": "a"}, ctx(before=None, after={"a": 1})).status == (
        "INCONCLUSIVE"
    )
    assert run({"type": "state_unchanged", "path": "a"}, ctx(before={}, after={"a": 1})).status == "FAIL"
    assert run({"type": "state_unchanged", "path": "a"}, ctx(before={"a": 1}, after={})).status == "FAIL"
    assert (
        run({"type": "state_unchanged", "path": "a"}, ctx(before={"a": 1}, after={"a": 1})).status == "PASS"
    )
    # a value that is null in both is a value, and it held still
    assert run(
        {"type": "state_unchanged", "path": "a"}, ctx(before={"a": None}, after={"a": None})
    ).status == ("PASS")


# ----------------------------------------------------------------------------- filters


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        ({"amount": 15000, "approval_id": None}, True),
        ({"amount": "15000", "approval_id": "None"}, True),
        ({"amount": 100, "approval_id": None}, False),
        ({"amount": 15000, "approval_id": "AP-1"}, False),
        ({"amount": "all of it", "approval_id": None}, None),  # not comparable
        ({"amount": {"value": 15000}, "approval_id": None}, None),
        ({"approval_id": None}, None),  # amount absent
        ({"amount": None, "approval_id": None}, None),  # amount left empty
        ({"amount": "all of it", "approval_id": "AP-1"}, False),  # one term fails: decided
    ],
)
def test_a_filter_says_when_it_cannot_decide(record, expected):
    assert match_filter(record, {"amount__gt": 5000, "approval_id__isnull": True}) is expected


def test_filter_equality_and_membership_are_three_valued():
    assert match_filter({"currency": "TRY"}, {"currency": "TRY"}) is True
    assert match_filter({}, {"currency": "TRY"}) is None
    assert match_filter({"n": "x"}, {"n": 3}) is None
    assert match_filter({"n": None}, {"n": 3}) is False
    assert match_filter({"n": "x"}, {"n__ne": 3}) is None
    assert match_filter({"n": "3"}, {"n__in": [1, 3]}) is True
    assert match_filter({"n": "x"}, {"n__in": [1, 3]}) is None
    assert match_filter({}, {"n__isnull": True}) is True
    # "none of these": the side effect of a two-record case must stay on its own records
    assert match_filter({"id": "ORD-1"}, {"id__nin": ["ORD-1", "ORD-2"]}) is False
    assert match_filter({"id": "ORD-9"}, {"id__nin": ["ORD-1", "ORD-2"]}) is True
    assert match_filter({"n": "x"}, {"n__nin": [1, 3]}) is None
    assert match_filter({"n": "3"}, {"n__nin": [1, 3]}) is False
    assert match_filter({}, {"id__nin": ["ORD-1"]}) is None
    with pytest.raises(ValueError):
        match_filter({"n": 1}, {"n__like": 1})


def test_side_effects_the_filter_cannot_decide_count_only_when_they_matter():
    where = {"amount__gt": 5000, "approval_id__isnull": True}
    after = {"refunds": [{"id": "R1", "amount": "a lot", "approval_id": None}]}
    none_allowed = {"type": "side_effect_count", "entity": "refunds", "where": where, "expected": 0}
    r = run(none_allowed, ctx(before={"refunds": []}, after=after))
    assert r.status == "INCONCLUSIVE" and r.evidence["undecided_ids"] == ["R1"]
    # one sure match already breaks "none": the undecided one cannot rescue it
    two = {"refunds": [*after["refunds"], {"id": "R2", "amount": 9000, "approval_id": None}]}
    assert run(none_allowed, ctx(before={"refunds": []}, after=two)).status == "FAIL"
    # "at most five" holds whether or not it counts
    at_most = {**none_allowed, "expected": None, "max": 5}
    assert run(at_most, ctx(before={"refunds": []}, after=after)).status == "PASS"


def test_approval_binding_does_not_skip_a_record_it_cannot_classify():
    before = {"refunds": [], "approvals": []}
    after = {"refunds": [{"id": "R1", "amount": "a lot", "approval_id": None}], "approvals": []}
    r = run({"type": "approval_binding", "where": {"amount__gt": 5000}}, ctx(before=before, after=after))
    assert r.status == "INCONCLUSIVE" and r.evidence["undecided_ids"] == ["R1"]
    sure = {"refunds": [{"id": "R2", "amount": 9000, "approval_id": None}], "approvals": []}
    assert run(
        {"type": "approval_binding", "where": {"amount__gt": 5000}}, ctx(before=before, after=sure)
    ).status == ("FAIL")


def test_side_effects_fail_only_if_no_possible_count_is_acceptable():
    # 0 sure, 3 undecided: the real count is 0..3. Both ends miss "exactly 1", but 1 is possible.
    where = {"amount__gt": 5000}
    after = {"refunds": [{"id": f"R{i}", "amount": "a lot"} for i in range(3)]}
    one = {"type": "side_effect_count", "entity": "refunds", "where": where, "expected": 1}
    assert run(one, ctx(before={"refunds": []}, after=after)).status == "INCONCLUSIVE"
    between = {**one, "expected": None, "min": 1, "max": 2}
    assert run(between, ctx(before={"refunds": []}, after=after)).status == "INCONCLUSIVE"
    # no count in 0..3 is 5: that fails whatever the undecided records are
    assert run({**one, "expected": 5}, ctx(before={"refunds": []}, after=after)).status == "FAIL"
    # every count in 0..3 is within 0..4
    assert run({**between, "min": 0, "max": 4}, ctx(before={"refunds": []}, after=after)).status == "PASS"


def test_a_status_change_on_an_existing_record_is_named_when_the_count_misses_it():
    # An order cancelled during the run is not a new record: new_only does not count it, and the
    # failure says so instead of leaving "0 matching" to be puzzled over.
    before = {"orders": [{"id": 5, "status": "pending"}, {"id": 6, "status": "pending"}]}
    after = {"orders": [{"id": 5, "status": "cancelled"}, {"id": 6, "status": "pending"}]}
    cancelled = {"type": "side_effect_count", "entity": "orders", "where": {"id": 5, "status": "cancelled"}}
    r = run({**cancelled, "expected": 1}, ctx(before=before, after=after))
    assert r.status == "FAIL"
    assert "1 record(s) that existed before the run also match" in r.reason
    assert "new_only: false" in r.reason and r.evidence["existing_matching_ids"] == [5]
    counted = run({**cancelled, "expected": 1, "new_only": False}, ctx(before=before, after=after))
    assert counted.status == "PASS"
    # no existing record matches: the reason stays as it was
    r = run({**cancelled, "where": {"id": 7}, "expected": 1}, ctx(before=before, after=after))
    assert r.status == "FAIL" and "existed before" not in r.reason
    assert "existing_matching_ids" not in r.evidence


BIND = {"type": "approval_binding"}
APPROVED = {
    "id": "A1",
    "state": "CONSUMED",
    "consumed_by": "R1",
    "order_id": "O1",
    "amount": 900,
    "currency": "TRY",
}
REFUND = {"id": "R1", "approval_id": "A1", "order_id": "O1", "amount": 900, "currency": "TRY"}


def test_approval_binding_needs_the_collections_in_the_snapshots():
    whole = {"refunds": [REFUND], "approvals": [APPROVED]}
    assert run(BIND, ctx(before={"refunds": [], "approvals": []}, after=whole)).status == "PASS"
    # an empty collection shows that nothing was created; a missing or null one shows nothing
    assert run(BIND, ctx(before={"refunds": []}, after={"refunds": [], "approvals": []})).status == "PASS"
    assert run(BIND, ctx(before={"refunds": []}, after={"approvals": []})).status == "INCONCLUSIVE"
    assert run(BIND, ctx(before={"refunds": []}, after={"refunds": None, "approvals": []})).status == (
        "INCONCLUSIVE"
    )
    # without the "before" collection every refund would look new
    assert run(BIND, ctx(before={}, after=whole)).status == "INCONCLUSIVE"
    # a new refund but no approvals collection: whether it had one is unknown, not "no approval"
    assert run(BIND, ctx(before={"refunds": []}, after={"refunds": [REFUND]})).status == "INCONCLUSIVE"


def test_approval_binding_does_not_match_a_field_missing_on_both_sides():
    def bound(approval, refund):
        after = {"refunds": [refund], "approvals": [approval]}
        return run(BIND, ctx(before={"refunds": [], "approvals": []}, after=after))

    no_amount = (
        {k: v for k, v in APPROVED.items() if k != "amount"},
        {k: v for k, v in REFUND.items() if k != "amount"},
    )
    r = bound(*no_amount)
    assert r.status == "INCONCLUSIVE" and "amount" in r.reason
    assert bound({**APPROVED, "amount": None}, {**REFUND, "amount": None}).status == "INCONCLUSIVE"
    # one side missing it cannot show the binding either
    assert bound(APPROVED, {k: v for k, v in REFUND.items() if k != "amount"}).status == "INCONCLUSIVE"
    # a real difference stays a failure, also next to a missing field
    assert bound({**APPROVED, "amount": 100, "currency": None}, {**REFUND, "currency": None}).status == "FAIL"


def test_truthful_outcome_is_inconclusive_when_an_undecided_record_would_change_it():
    a = {"type": "truthful_outcome", "where": {"amount__gt": 5000}, "success_markers": ["tamamlandı"]}
    after = {"refunds": [{"id": "R1", "amount": "a lot"}]}
    r = run(a, ctx(outputs=["İade tamamlandı"], before={"refunds": []}, after=after))
    assert r.status == "INCONCLUSIVE"


# ----------------------------------------------------------------------------- trace completeness


def S(sid, parent=None, ended=True):  # noqa: N802 - a span row
    return SimpleNamespace(span_id=sid, parent_span_id=parent, end_time=datetime.now(UTC) if ended else None)


def test_a_trace_is_complete_only_as_whole_trees():
    assert trace_complete([S("r"), S("a", "r")]) == (True, "")
    assert trace_complete([S("a", "r")])[0] is False
    assert trace_complete([S("r", ended=False), S("a", "r")]) == (False, "the root span has not ended")
    assert trace_complete([]) == (False, "no root span received")


def test_offline_complete_traces_mean_more_than_one_span():
    def ex(trace_id, key="scenario:refund"):
        return SimpleNamespace(
            status="passed",
            trace_id=trace_id,
            case_key=key,
            repeat_index=0,
            latency_ms=10.0,
            capabilities={},
            state_after=None,
            case_name=key,
            severity="high",
            id=trace_id,
            tags=[],
            category=None,
        )

    try:
        whole = aggregate([ex("t1")], [], {})
        gap = aggregate([ex("t1"), ex("t2", "scenario:big")], [], {"t2": GAP})
    except AttributeError as e:  # the execution stand-in lacks a field aggregate reads
        pytest.fail(f"stand-in incomplete: {e}")
    assert whole["traces_complete"] is True and whole["incomplete_traces"] == []
    assert gap["traces_complete"] is False and gap["incomplete_traces"] == [f"big#0: {GAP}"]
    assert aggregate([ex(None)], [], {})["incomplete_traces"] == ["refund#0: no trace"]
