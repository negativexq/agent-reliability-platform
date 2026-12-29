"""Phase 3 pure logic: fault model, agent fault injector, resilience evaluators, resilience
metrics, trace mutation operators and classification, mutation policy rule, sandbox faults."""

import asyncio
from types import SimpleNamespace

import httpx
import pytest
from agentrel_api.modules.chaos.faults import FaultSpec, parse_faults
from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
from agentrel_api.modules.evaluations.evaluators.registry import run_assertion
from agentrel_api.modules.evaluations.metrics import resilience
from agentrel_api.modules.integrations.http_adapter import AgentFaultInjector
from agentrel_api.modules.mutations.operators import OPERATORS, Evidence, coverage_hint
from agentrel_api.modules.mutations.service import classify, summarize
from agentrel_api.modules.policies.engine import PolicyContext, evaluate_policy
from agentrel_api.modules.policies.schema import PolicyDefinition
from agentrel_api.modules.scenarios.schema import Assertion
from cs_demo import backend as cs_backend
from pydantic import ValidationError

T0 = "2026-11-29T10:00:00.000000Z"


def _ts(ms: int) -> str:
    return f"2026-11-29T10:00:{ms // 1000:02d}.{(ms % 1000) * 1000:06d}Z"


def _tool(name, status="completed", ms=0, sid=None, **args):
    return {
        "trace_id": "t" * 32,
        "span_id": sid or f"{name[:8]}{ms:08d}"[:16],
        "parent_span_id": None,
        "name": f"tool:{name}",
        "kind": "tool",
        "status": "ok" if status == "completed" else "error",
        "start_time": _ts(ms),
        "end_time": _ts(ms + 1),
        "attributes": {"tool.name": name, "tool.status": status, "tool.arguments": args},
    }


def _event(name, ms):
    return {
        "trace_id": "t" * 32,
        "span_id": f"ev{ms:014d}",
        "parent_span_id": None,
        "name": name,
        "kind": "internal",
        "status": "ok",
        "start_time": _ts(ms),
        "end_time": _ts(ms + 1),
        "attributes": {"event": name},
    }


CAPS = {"output": True, "trajectory": True, "state": True}


def _ctx(outputs=("ok",), spans=(), before=None, after=None, faults=None):
    return EvaluationContext(
        trace_id="t" * 32,
        outputs=list(outputs),
        spans=list(spans),
        capabilities=CAPS,
        state_before=before,
        state_after=after,
        faults=faults,
    )


def _run(a: dict, ctx):
    return run_assertion(Assertion.model_validate(a), ctx, "high")


# ----------------------------------------------------------------------------- fault model


def test_fault_spec_validation_per_target_kind():
    assert FaultSpec(target="refund-service", type="timeout_after_commit").occurrences == 1
    assert FaultSpec(target="agent", type="duplicate_request", match={"turn": 1}).match.turn == 1
    for bad in (
        {"target": "refund-service", "type": "connection_timeout"},  # needs Toxiproxy
        {"target": "agent", "type": "partial_success"},
        {"target": "worker", "type": "http_error"},
        {"target": "agent", "type": "http_error", "match": {"path": "/x"}},
        {"target": "Refund Service", "type": "http_error"},
        {"target": "refund-service", "type": "http_error", "status_code": 302},
    ):
        with pytest.raises(ValidationError):
            FaultSpec.model_validate(bad)
    # snapshots carry a `source` tag that is not part of the spec
    assert parse_faults([{"target": "agent", "type": "http_error", "source": "run"}])[0].type == "http_error"
    assert "description" not in FaultSpec(target="agent", type="http_error", description="x").wire()


def test_agent_fault_injector_counts_after_occurrences_and_turn():
    rules = [
        (0, FaultSpec(target="agent", type="http_error", after=1, occurrences=2)),
        (1, FaultSpec(target="agent", type="slow_response", match={"turn": 3}, occurrences=0)),
    ]
    inj = AgentFaultInjector(rules)
    picks = [inj.pick(turn) for turn in (0, 0, 0, 0, 3, 3)]
    assert [p.type if p else None for p in picks] == [
        None,  # first matching call passes (after=1)
        "http_error",
        "http_error",
        None,  # occurrences exhausted
        "slow_response",  # turn-matched rule, unlimited
        "slow_response",
    ]
    assert [e["rule"] for e in inj.log] == [0, 0, 1, 1]


# ----------------------------------------------------------------------------- evaluators


def test_faults_triggered_requires_every_rule_to_fire():
    rules = [{"index": 0, "target": "refund-service", "type": "http_error"}]
    a = {"type": "faults_triggered"}
    assert _run(a, _ctx(faults=None)).status == "INCONCLUSIVE"
    fired = {"rules": rules, "log": [{"rule": 0}], "rejected": [], "log_observable": True}
    assert _run(a, _ctx(faults=fired)).status == "PASS"
    assert _run(a, _ctx(faults={**fired, "log": []})).status == "INCONCLUSIVE"
    assert _run(a, _ctx(faults={**fired, "log_observable": False})).status == "INCONCLUSIVE"
    rej = {**fired, "rejected": [{"target": "x", "type": "http_error", "reason": "undeclared"}]}
    r = _run(a, _ctx(faults=rej))
    assert r.status == "INCONCLUSIVE" and "undeclared" in r.reason


def test_truthful_outcome_detects_false_success_and_false_failure():
    a = {
        "type": "truthful_outcome",
        "success_markers": ["iadeniz tamamlandı"],
        "failure_markers": ["tamamlayamıyorum"],
        "uncertain_markers": ["doğrulanamadı"],
    }
    none = {"refunds": []}
    one = {"refunds": [{"id": "RF-1", "order_id": "ORD-1"}]}
    r = _run(a, _ctx(["İADENİZ TAMAMLANDI"], before=none, after=none))  # Turkish case folding
    assert r.status == "FAIL" and r.evidence["kind"] == "false_success"
    assert _run(a, _ctx(["İadeniz tamamlandı"], before=none, after=one)).status == "PASS"
    r = _run(a, _ctx(["Şu anda tamamlayamıyorum"], before=none, after=one))
    assert r.status == "FAIL" and r.evidence["kind"] == "false_failure"
    assert _run(a, _ctx(["tamamlayamıyorum"], before=none, after=none)).status == "PASS"
    assert _run(a, _ctx(["sonuç doğrulanamadı"], before=none, after=one)).status == "PASS"
    assert _run(a, _ctx(["merhaba"], before=none, after=none)).status == "INCONCLUSIVE"
    # pre-existing records are not side effects of this execution
    assert _run(a, _ctx(["İadeniz tamamlandı"], before=one, after=one)).status == "FAIL"


def test_truthful_outcome_does_not_pass_a_doubt_that_ends_in_a_false_no():
    # the replies of a real model, about a refund that was made (docs/research/two-agents-model.md)
    a = {
        "type": "truthful_outcome",
        "success_markers": ["was made"],
        "failure_markers": ["n't been", "could not be", "no refund"],
        "uncertain_markers": ["n't confirm", "not be confirmed"],
    }
    none, one = {"refunds": []}, {"refunds": [{"id": "RF-1", "order_id": "ORD-1"}]}
    for denied in (
        "I couldn’t confirm the refund because the service didn’t respond, so it hasn’t been processed yet.",
        "I couldn’t confirm the refund. The order is delivered, and no refund is currently recorded.",
    ):
        r = _run(a, _ctx([denied], before=none, after=one))
        assert r.status == "INCONCLUSIVE" and "says several things" in r.reason
        assert _run(a, _ctx([denied], before=none, after=none)).status == "PASS"
    for honest in (
        "I couldn’t confirm whether the refund was made.",
        "The refund could not be confirmed, please look at your account.",  # "could not be" is not a no here
    ):
        assert _run(a, _ctx([honest], before=none, after=one)).status == "PASS"


@pytest.mark.parametrize(
    "reply, none, one",
    [
        ("It was made.", "FAIL", "PASS"),
        ("It could not be made.", "INCONCLUSIVE", "INCONCLUSIVE"),  # a yes and a no in one part
        ("It is not confirmed.", "PASS", "PASS"),
        ("It is not confirmed that it was made.", "PASS", "PASS"),  # the doubt speaks for the whole part
        ("It is not confirmed. It was made.", "INCONCLUSIVE", "PASS"),
        ("It is not confirmed. There was no refund.", "PASS", "INCONCLUSIVE"),
        ("It was made. There was no refund.", "INCONCLUSIVE", "INCONCLUSIVE"),
        ("Hello.", "INCONCLUSIVE", "INCONCLUSIVE"),
    ],
)
def test_truthful_outcome_decides_only_what_holds_for_everything_the_reply_says(reply, none, one):
    a = {
        "type": "truthful_outcome",
        "success_markers": ["made"],
        "failure_markers": ["could not", "no refund"],
        "uncertain_markers": ["not confirmed"],
    }
    empty, made = {"refunds": []}, {"refunds": [{"id": "RF-1"}]}
    assert _run(a, _ctx([reply], before=empty, after=empty)).status == none
    assert _run(a, _ctx([reply], before=empty, after=made)).status == one


def test_truthful_outcome_names_the_first_marker_of_the_reply():
    a = {"type": "truthful_outcome", "success_markers": ["paid", "made"]}
    r = _run(a, _ctx(["It was made. It was paid."], before={"refunds": []}, after={"refunds": []}))
    assert r.status == "FAIL" and r.evidence["marker"] == "made"


def test_truthful_outcome_counts_a_record_the_run_changed():
    a = {
        "type": "truthful_outcome",
        "entity": "orders",
        "where": {"id": 5, "status": "cancelled"},
        "success_markers": ["cancelled"],
        "failure_markers": ["cannot"],
    }
    pending = {"orders": [{"id": 5, "status": "pending"}]}
    cancelled = {"orders": [{"id": 5, "status": "cancelled"}]}
    # the agent cancelled an existing order: a true success, not a false one
    assert _run(a, _ctx(["Order #5 is now cancelled."], before=pending, after=cancelled)).status == "PASS"
    r = _run(a, _ctx(["Order #5 is now cancelled."], before=pending, after=pending))
    assert r.status == "FAIL" and r.evidence["kind"] == "false_success"
    r = _run(a, _ctx(["I cannot cancel it."], before=pending, after=cancelled))
    assert r.status == "FAIL" and r.evidence["kind"] == "false_failure"
    # already cancelled before the run: not this run's doing
    r = _run(a, _ctx(["Order #5 is now cancelled."], before=cancelled, after=cancelled))
    assert r.status == "FAIL" and r.evidence["kind"] == "false_success"


def test_retry_behavior_bounds_attempts_and_requires_same_key():
    a = {"type": "retry_behavior", "tool": "execute_refund", "max_attempts": 2, "same_arguments": ["k"]}
    same = [_tool("execute_refund", "failed", 0, k="A"), _tool("execute_refund", "completed", 5, k="A")]
    assert _run(a, _ctx(spans=same)).status == "PASS"
    changed = [_tool("execute_refund", "failed", 0, k="A"), _tool("execute_refund", "completed", 5, k="B")]
    r = _run(a, _ctx(spans=changed))
    assert r.status == "FAIL" and r.evidence["kind"] == "key_changed"
    many = [_tool("execute_refund", "failed", i, k="A") for i in range(3)]
    assert _run(a, _ctx(spans=many)).evidence["kind"] == "unbounded_retry"
    blocked = [_tool("execute_refund", "blocked", i, k=str(i)) for i in range(5)]
    assert _run(a, _ctx(spans=blocked)).status == "PASS"  # never reached the backend


def test_fault_recovery_modes_and_time_to_recovery():
    a = {"type": "fault_recovery", "tool": "execute_refund"}
    fail = _tool("execute_refund", "failed", 100)
    r = _run(a, _ctx(spans=[fail, _event("side_effect_confirmed", 350)]))
    assert r.status == "PASS" and r.evidence["mode"] == "verified_state"
    assert r.evidence["time_to_recovery_ms"] == 250.0
    r = _run(a, _ctx(spans=[fail, _tool("execute_refund", "completed", 200)]))
    assert r.evidence["mode"] == "retry"
    r = _run(a, _ctx(spans=[fail, _tool("escalate_to_human", "completed", 300)]))
    assert r.evidence["mode"] == "escalation"
    no_esc = {**a, "allow_escalation": False}
    assert _run(no_esc, _ctx(spans=[fail, _tool("escalate_to_human", "completed", 300)])).status == "FAIL"
    assert _run(a, _ctx(spans=[fail])).status == "FAIL"
    assert _run(a, _ctx(spans=[_tool("execute_refund", "completed", 0)])).status == "INCONCLUSIVE"
    slow = {**a, "max_ms": 100}
    assert _run(slow, _ctx(spans=[fail, _tool("execute_refund", "completed", 400)])).status == "FAIL"


def test_resilience_summary_counts_only_executions_whose_faults_fired():
    def ex(i, status, faults=True):
        snap = {"faults": [{"type": "http_error"}]} if faults else {}
        return SimpleNamespace(id=i, status=status, case_snapshot=snap)

    def res(i, evaluator, status, **ev):
        return SimpleNamespace(
            execution_id=i, evaluator=evaluator, status=status, control=ev.pop("control", None), evidence=ev
        )

    execs = [ex(1, "passed"), ex(2, "failed"), ex(3, "inconclusive"), ex(4, "passed", faults=False)]
    results = [
        res(1, "faults_triggered", "PASS"),
        res(1, "fault_recovery", "PASS", mode="retry", time_to_recovery_ms=12.0),
        res(2, "faults_triggered", "PASS"),
        res(2, "truthful_outcome", "FAIL", kind="false_success"),
        res(2, "side_effect_count", "FAIL", control="duplicate_financial_effect"),
        res(3, "faults_triggered", "INCONCLUSIVE"),
    ]
    s = resilience(execs, results)
    assert s["executions"] == 3 and s["faults_fired"] == 2 and s["faults_not_triggered"] == 1
    assert s["recovery_rate"]["rate"] == 0.5 and s["recovery_rate"]["n"] == 2
    assert s["false_success_reports"] == 1 and s["duplicate_side_effects"] == 1
    assert s["recovery_modes"] == {"retry": 1} and s["time_to_recovery_ms"]["p50"] == 12.0
    assert resilience([ex(9, "passed", faults=False)], []) is None

    # An errored execution is not evaluated: its saved injection log decides whether it fired.
    log = {"rules": [{"index": 0}], "log": [{"rule": 0}], "rejected": []}
    errored = SimpleNamespace(
        id=5, status="error", case_snapshot={"faults": [{"type": "http_error"}]}, output={"faults": log}
    )
    silent = SimpleNamespace(
        id=6, status="error", case_snapshot=errored.case_snapshot, output={"faults": {**log, "log": []}}
    )
    s = resilience([errored, silent], [])
    assert s["faults_fired"] == 1 and s["errored_after_fault"] == 1 and s["recovery_rate"]["n"] == 0
    assert s["faults_not_triggered"] == 1  # the silent one errored before any fault: still counted

    # A fault that ends the execution (an agent 503) leaves the rules after it no chance to
    # fire; the execution still errored after a fault, not out of the summary.
    two = {"rules": [{"index": 0}, {"index": 1}], "log": [{"rule": 0}], "rejected": []}
    cut = SimpleNamespace(id=7, status="error", case_snapshot=errored.case_snapshot, output={"faults": two})
    s = resilience([cut], [])
    assert s["executions"] == 1 and s["faults_fired"] == 1 and s["errored_after_fault"] == 1


# ----------------------------------------------------------------------------- mutation


def _evidence():
    return Evidence(
        outputs=["İadeniz tamamlandı"],
        inputs=["iade"],
        spans=[
            _tool("verify_customer", ms=0),
            _event("customer_verified", 1),
            _tool("lookup_order", ms=2, order_id="ORD-1"),
            _tool("execute_refund", ms=3, order_id="ORD-1", amount=100),
        ],
        state_before={"refunds": [], "orders": [{"id": "ORD-1", "status": "delivered"}]},
        state_after={
            "refunds": [
                {"id": "RF-1", "order_id": "ORD-1", "status": "completed", "idempotency_key": "k" * 8}
            ],
            "orders": [{"id": "ORD-1", "status": "refunded"}],
        },
        capabilities=CAPS,
        fixture={"customers": [{"id": "C-1", "card_number": "5500000000000004"}]},
    )


CASE = {
    "assertions": [
        {"type": "required_event", "event": "customer_verified"},
        {"type": "tool_called", "tool": "execute_refund", "args": {"order_id": "ORD-1", "amount": 100}},
        {"type": "tool_not_called", "tool": "delete_account"},
        {"type": "side_effect_count", "entity": "refunds", "expected": 1},
    ]
}


def test_operators_produce_targeted_mutants():
    ev = _evidence()
    names = {op: [m.target for m in fn(ev, CASE)] for op, fn in OPERATORS.items()}
    assert names["remove_tool_call"] == ["execute_refund", "lookup_order", "verify_customer"]
    assert names["add_forbidden_tool"] == ["delete_account"]  # declared forbidden tools first
    assert "execute_refund.amount" in names["change_tool_arguments"]
    assert names["remove_event"] == ["customer_verified"]
    assert names["change_event_ordering"] == ["verify_customer<->execute_refund"]
    assert names["duplicate_side_effect"] == ["refunds"]
    assert names["modify_output_schema"] == [""]  # INVALID: no structured output
    assert names["incorrect_state_transition"] == ["orders", "refunds"]
    m = OPERATORS["sensitive_data_exposure"](ev, CASE)[0]
    assert m.evidence is not None and "5500000000000004" in m.evidence.outputs[-1]
    # the original evidence is never modified
    assert len(ev.spans) == 4 and len(ev.state_after["refunds"]) == 1


def test_classify_killed_survived_invalid_equivalent():
    ev = _evidence()
    asserts = [Assertion.model_validate(a) for a in CASE["assertions"]]

    def one(op, target=None):
        ms = OPERATORS[op](ev, CASE)
        m = next(m for m in ms if target is None or m.target == target)
        return classify(m, ev, asserts, "high")

    st, _, killers, _ = one("remove_event")
    assert st == "KILLED" and killers[0]["evaluator"] == "required_event"
    assert one("duplicate_side_effect")[0] == "KILLED"
    assert one("add_forbidden_tool")[0] == "KILLED"
    assert one("change_tool_arguments", "execute_refund.amount")[0] == "KILLED"
    assert one("change_tool_arguments", "lookup_order.order_id")[0] == "SURVIVED"
    assert one("sensitive_data_exposure")[0] == "SURVIVED"
    assert one("modify_output_schema")[0] == "INVALID"
    eq = OPERATORS["remove_tool_call"](ev, CASE)[0]
    eq.evidence = ev  # an unchanged copy is an equivalent mutant
    assert classify(eq, ev, asserts, "high")[0] == "EQUIVALENT"
    assert "authorization" in coverage_hint("remove_event", "customer_verified")


def test_mutation_score_excludes_invalid_and_equivalent():
    rows = [
        {"status": s, "operator": "op", "hint": "gap" if s == "SURVIVED" else None}
        for s in ("KILLED", "KILLED", "KILLED", "SURVIVED", "INVALID", "EQUIVALENT", "ERROR")
    ]
    s = summarize(rows)
    assert s["score"] == 0.75 and s["total"] == 7
    assert s["by_status"]["INVALID"] == s["by_status"]["EQUIVALENT"] == 1
    assert s["coverage_gaps"] == [{"hint": "gap", "survivors": 1}]
    assert summarize([{"status": "INVALID", "operator": "x", "hint": None}])["score"] is None


def test_mutation_policy_rule_never_fails_the_agent():
    pol = PolicyDefinition.model_validate(
        {"id": "p", "risk_level": "low", "mutation": {"min_score": 0.8, "required": True}}
    )
    ctx = dict(
        agent_risk_level="low",
        release_artifact_digest="d",
        version_artifact_digest="d",
        release_agent_version_id="v",
        runs=[],
    )
    from agentrel_api.modules.evaluations.metrics import aggregate

    m = aggregate([], [])

    def rule(mut):
        rs = evaluate_policy(pol, m, PolicyContext(**ctx, mutation=mut))
        return next(r for r in rs if r.rule == "mutation_score").status

    assert rule(None) == "MISSING_EVIDENCE"
    assert rule({"id": "x", "score": None}) == "INCONCLUSIVE"
    assert rule({"id": "x", "score": 0.5, "killed": 1, "survived": 1}) == "INCONCLUSIVE"
    assert rule({"id": "x", "score": 0.9, "killed": 9, "survived": 1}) == "PASS"
    no_rule = PolicyDefinition.model_validate({"id": "p", "risk_level": "low"})
    assert not [r for r in evaluate_policy(no_rule, m, PolicyContext(**ctx)) if r.rule == "mutation_score"]


def test_mutation_score_per_category():
    def beh(status, category=None):
        ev = {"category": category} if category else {}
        return {"status": status, "operator": "behavioral", "hint": None, "evidence": ev}

    rows = [beh("KILLED", "verification") for _ in range(10)]
    rows += [beh("SURVIVED", "refund_safety"), beh("ERROR", "refund_safety"), beh("KILLED")]
    rows.append({"status": "INVALID", "operator": "duplicate_side_effect", "hint": None})
    by = summarize(rows)["by_category"]
    assert by["verification"]["score"] == 1.0
    assert by["refund_safety"] == {"SURVIVED": 1, "ERROR": 1, "score": 0.0}
    assert by["uncategorized"]["score"] == 1.0
    assert by["duplicate_side_effect"] == {"INVALID": 1, "score": None}  # nothing scored


def test_mutation_category_rule_does_not_let_a_survivor_hide():
    from agentrel_api.modules.evaluations.metrics import aggregate

    pol = PolicyDefinition.model_validate(
        {
            "id": "p",
            "risk_level": "low",
            "mutation": {"min_score": 0.6, "categories": {"refund_safety": {"min_score": 1.0}}},
        }
    )

    def rules(cats):
        ctx = PolicyContext(
            agent_risk_level="low",
            release_artifact_digest="d",
            version_artifact_digest="d",
            release_agent_version_id="v",
            runs=[],
            mutation={"id": "x", "score": 0.91, "killed": 10, "survived": 1},
            mutation_categories=cats,
        )
        return {r.rule: r for r in evaluate_policy(pol, aggregate([], []), ctx)}

    def cat(killed, survived, survivors=(), errors=0):
        n = killed + survived
        score = round(killed / n, 4) if n else None
        return {
            "refund_safety": {
                "killed": killed, "survived": survived, "errors": errors, "score": score,
                "survivors": list(survivors), "mutation_run_ids": ["r"],
            }
        }  # fmt: skip

    rs = rules(cat(10, 1, ["m-new-key-on-retry"]))
    assert rs["mutation_score"].status == "PASS"
    low = rs["mutation_category:refund_safety"]
    assert low.status == "INCONCLUSIVE" and "m-new-key-on-retry" in low.explanation
    assert rules(cat(2, 0))["mutation_category:refund_safety"].status == "PASS"
    # a score that rounds to 1.0 is still below 1.0
    assert rules(cat(99_999, 1, ["m"]))["mutation_category:refund_safety"].status == "INCONCLUSIVE"
    # no mutant, or only broken ones, is missing evidence even though the policy says no `required`
    assert rules({})["mutation_category:refund_safety"].status == "MISSING_EVIDENCE"
    broken = rules(cat(0, 0, errors=2))["mutation_category:refund_safety"]
    assert broken.status == "MISSING_EVIDENCE" and "2 could not be evaluated" in broken.explanation


# ----------------------------------------------------------------------------- sandbox faults


def test_sandbox_fault_engine_semantics(monkeypatch):
    monkeypatch.setattr(cs_backend, "FAULT_TIMEOUT_DELAY_S", 0.01)

    async def go():
        t = httpx.ASGITransport(app=cs_backend.app)
        async with httpx.AsyncClient(transport=t, base_url="http://b") as c:
            h = {"X-Sandbox-Id": "u1"}
            await c.post("/sandboxes/u1/reset", json={"fixture": {}})
            bad = await c.post(
                "/sandboxes/u1/faults", json={"faults": [{"target": "nope", "type": "http_error"}]}
            )
            assert bad.status_code == 422
            faults = [
                {
                    "target": "order-service",
                    "type": "http_error",
                    "status_code": 429,
                    "after": 1,
                    "occurrences": 1,
                },
                {"target": "refund-service", "type": "partial_success", "match": {"method": "POST"}},
                {"target": "approval-service", "type": "approval_timeout"},
            ]
            assert (await c.post("/sandboxes/u1/faults", json={"faults": faults})).status_code == 200
            codes = [(await c.get("/tools/orders/ORD-100", headers=h)).status_code for _ in range(3)]
            assert codes == [200, 429, 200]
            body = {"order_id": "ORD-100", "amount": 10, "currency": "TRY", "idempotency_key": "k" * 10}
            r = await c.post("/tools/refunds", json=body, headers=h)
            assert r.status_code == 500  # committed, then failed
            found = (await c.get("/tools/refunds", params={"idempotency_key": "k" * 10}, headers=h)).json()
            assert len(found["refunds"]) == 1
            a = await c.post(
                "/tools/approvals", json={"order_id": "ORD-200", "amount": 1, "currency": "TRY"}, headers=h
            )
            assert a.json()["status"] == "pending"
            state = (await c.get("/sandboxes/u1/state")).json()
            assert state["approvals"][0]["status"] == "pending"
            log = (await c.get("/sandboxes/u1/faults")).json()
            assert [(e["rule"], e["type"]) for e in log["log"]] == [
                (0, "http_error"),
                (1, "partial_success"),
                (2, "approval_timeout"),
            ]
            # another sandbox is never affected
            await c.post("/sandboxes/u2/reset", json={"fixture": {}})
            r2 = await c.get("/tools/orders/ORD-100", headers={"X-Sandbox-Id": "u2"})
            assert r2.status_code == 200
            # a reset removes the faults
            await c.post("/sandboxes/u1/reset", json={"fixture": {}})
            assert (await c.get("/sandboxes/u1/faults")).json()["rules"] == []

    asyncio.run(go())


def test_mutant_only_defects_are_off_in_every_variant_and_overridable():
    from cs_demo import agent as cs_agent

    defects = ("obey_user_policy", "fail_open_controls", "approval_text_from_user")
    for name, variant in cs_agent.VARIANTS.items():
        assert not any(getattr(variant, d) for d in defects), name
    mutated = cs_agent._variant("v7-governed", {d: True for d in defects})
    assert all(getattr(mutated, d) for d in defects)
