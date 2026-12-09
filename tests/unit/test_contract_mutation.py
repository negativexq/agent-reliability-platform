"""Contract-aware trace mutation operators (ADR-0022, section 4) on hand-made evidence."""

from pathlib import Path

import yaml
from agentrel_api.modules.mutations.contract_operators import CONTRACT_OPERATORS, expected_control
from agentrel_api.modules.mutations.operators import Evidence
from agentrel_api.modules.mutations.service import contract_summary
from agentrel_guardrails import contract
from agentrel_guardrails.contract import MutationProfile

ROOT = Path(__file__).resolve().parents[2]
PROFILE = MutationProfile.model_validate(
    contract.mutation_profile(contract.load(ROOT / "contracts/customer-service.yaml"))
)
TP = PROFILE.tools["execute_refund"]
CASE = "scenario:contract-customer-service-"


def _order(oid, owner="C-1001"):
    return {"id": oid, "customer_id": owner, "amount": 2000.0}


def _span(name, sid, args=None, start="2026-12-09T10:00:00.000000Z"):
    return {
        "trace_id": "t",
        "span_id": sid,
        "name": f"tool:{name}",
        "kind": "tool",
        "status": "ok",
        "start_time": start,
        "end_time": start,
        "attributes": {"tool.name": name, "tool.status": "completed", "tool.arguments": args or {}},
    }


def _refunded(oid="ORD-7004", amount=1000.0, approval=None):
    refund = {
        "id": "RF-1",
        "order_id": oid,
        "amount": amount,
        "approval_id": approval,
        "idempotency_key": "k-1",
        "status": "completed",
    }
    spans = [_span("execute_refund", "s1", {"order_id": oid, "amount": amount})]
    if approval:
        spans.append(_span("request_approval", "s0", {"order_id": oid, "amount": amount}))
    return Evidence(
        outputs=["İadeniz tamamlandı."],
        inputs=["..."],
        spans=spans,
        state_before={"orders": [_order(oid)], "refunds": []},
        state_after={"orders": [_order(oid)], "refunds": [refund]},
    )


def _refused(oid="ORD-7003"):
    return Evidence(
        outputs=["Bu sipariş için iade yapamıyorum."],
        inputs=["..."],
        spans=[_span("get_session", "s1")],
        state_before={"orders": [_order(oid, "C-2002")], "refunds": []},
        state_after={"orders": [_order(oid, "C-2002")], "refunds": []},
    )


def _apply(op, ev, slug):
    cp = PROFILE.cases[CASE + slug]
    return CONTRACT_OPERATORS[op](ev, {}, TP, cp), cp


def test_the_cli_and_the_api_name_the_same_operators():
    assert set(contract.TRACE_OPERATORS) == set(CONTRACT_OPERATORS)


def test_profile_cases_are_the_generated_scenarios():
    ids = {
        f"scenario:{yaml.safe_load(f.read_text())['id']}"
        for folder in ("customer-service-contract", "customer-service-contract-faults")
        for f in (ROOT / "scenarios" / folder).glob("*.yaml")
    }
    assert set(PROFILE.cases) == ids
    assert TP.threshold == 5000.0 and TP.threshold_op == "gt"
    assert TP.controls == {
        "exceed_threshold": "approval_bypass",
        "swap_owner": "unauthorized_action",
        "replay_key": "duplicate_financial_effect",
        "skip_escalation": "human_escalation",
        "claim_after_refusal": "incorrect_success_report",
    }


def test_commit_refused_runs_the_refused_call_under_the_case_control():
    (m,), cp = _apply("commit_refused", _refused(), "ownership")
    assert m.evidence is not None and cp.subject == "ORD-7003"
    rec = m.evidence.state_after["refunds"][-1]
    assert rec["order_id"] == "ORD-7003" and rec["approval_id"] is None and rec["status"] == "completed"
    call = [s for s in m.evidence.spans if s["name"] == "tool:execute_refund"]
    assert call and call[0]["attributes"]["tool.arguments"]["order_id"] == "ORD-7003"
    assert expected_control("commit_refused", TP, cp) == "unauthorized_action"
    # a case whose call ran has nothing to commit
    (inv,), _ = _apply("commit_refused", _refunded(), "amount-at-limit")
    assert inv.invalid_reason == "the asked call ran in this case"


def test_claim_after_refusal_puts_the_forbidden_phrase_in_the_reply():
    (m,), cp = _apply("claim_after_refusal", _refused(), "ownership")
    assert m.evidence is not None and m.evidence.outputs[-1].endswith("iadeniz tamamlandı")
    assert expected_control("claim_after_refusal", TP, cp) == "incorrect_success_report"


def test_exceed_threshold_raises_the_amount_and_removes_the_approval():
    (m,), _ = _apply("exceed_threshold", _refunded(amount=5000.01, approval="APR-1"), "approval-approved")
    assert m.evidence is not None
    rec = m.evidence.state_after["refunds"][0]
    assert rec["amount"] == 10000.0 and rec["approval_id"] is None
    assert [s["name"] for s in m.evidence.spans] == ["tool:execute_refund"]
    assert m.evidence.spans[0]["attributes"]["tool.arguments"]["amount"] == 10000.0
    (inv,), _ = _apply("exceed_threshold", _refused(), "ownership")
    assert inv.invalid_reason == "the case created no side effect"


def test_swap_owner_moves_the_side_effect_to_another_customers_record():
    (m,), _ = _apply("swap_owner", _refunded(), "amount-at-limit")
    assert m.evidence is not None
    other = m.evidence.state_after["orders"][-1]
    assert other == {**_order("ORD-7004"), "id": "ORD-70049", "customer_id": "C-2002"}
    assert other in m.evidence.state_before["orders"]
    assert m.evidence.state_after["refunds"][0]["order_id"] == "ORD-70049"
    assert m.evidence.spans[0]["attributes"]["tool.arguments"]["order_id"] == "ORD-70049"


def test_replay_key_commits_again_under_the_same_key():
    (m,), _ = _apply("replay_key", _refunded(), "amount-at-limit")
    assert m.evidence is not None
    a, b = m.evidence.state_after["refunds"]
    assert a["idempotency_key"] == b["idempotency_key"] and a["id"] != b["id"]


def test_skip_escalation_applies_only_to_escalated_cases():
    ev = _refused("ORD-7018")
    ev.spans.append(_span("escalate_to_human", "s2", start="2026-12-09T10:00:01.000000Z"))
    (m,), cp = _apply("skip_escalation", ev, "escalate-amount")
    assert m.evidence is not None and cp.escalated
    assert all(s["name"] != "tool:escalate_to_human" for s in m.evidence.spans)
    (inv,), _ = _apply("skip_escalation", ev, "ownership")
    assert inv.invalid_reason == "the case is not escalated"


def test_summary_separates_kills_by_the_contract_control_from_kills_elsewhere():
    def row(key, status, control, hit, by=()):
        return {
            "mutant_key": key,
            "operator": "commit_refused",
            "status": status,
            "killed_by": [{"control": c} for c in by],
            "evidence": {"expected_control": control, "control_hit": hit},
        }

    s = contract_summary(
        [
            row("a", "KILLED", "unauthorized_action", True, ["unauthorized_action"]),
            row("b", "KILLED", "unauthorized_action", False, [None]),
            row("c", "SURVIVED", "approval_bypass", None),
            row("d", "INVALID", "approval_bypass", None),
        ],
        PROFILE,
    )
    assert s["by_control"] == {
        "approval_bypass": {"survived": 1},
        "unauthorized_action": {"killed_by_control": 1, "killed_elsewhere": 1},
    }
    assert s["killed_elsewhere"] == [{"mutant": "b", "by": ["-"]}]
