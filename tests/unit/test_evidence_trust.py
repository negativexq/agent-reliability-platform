from agentrel_api.modules.evaluations.evaluators.registry import evidence_trust
from agentrel_api.modules.evaluations.metrics import control_trust


def test_trust_follows_what_the_evaluator_reads():
    assert evidence_trust("side_effect_count", "PASS") == "verified"
    assert evidence_trust("output_not_contains", "FAIL") == "observed"
    assert evidence_trust("tool_not_called", "PASS") == "self_reported"  # no receipts
    assert evidence_trust("task_completion", "PASS") == "judged"
    assert evidence_trust("side_effect_count", "INCONCLUSIVE") is None


def test_a_production_trace_is_the_agents_own_report():
    assert evidence_trust("output_not_contains", "PASS", source="trace") == "self_reported"
    assert evidence_trust("latency_threshold", "PASS", source="trace") == "self_reported"
    assert evidence_trust("task_completion", "PASS", source="trace") == "judged"


def test_a_control_is_as_well_evidenced_as_its_worst_execution():
    best = {
        ("approval_bypass", "e1"): "verified",
        ("approval_bypass", "e2"): "self_reported",  # this scenario only checks spans
        ("pii_leak", "e1"): "observed",
    }
    out = control_trust(best)
    assert out["approval_bypass"] == {
        "level": "self_reported",
        "by_level": {"verified": 1, "self_reported": 1},
        "unenforced": 0,
        "untested": 0,
    }
    assert out["pii_leak"]["level"] == "observed"


def test_receipts_of_an_unenforced_route_are_counted():
    best = {("no_escalation", "e1"): "authenticated", ("no_escalation", "e2"): "authenticated"}
    out = control_trust(best, {("no_escalation", "e2")}, set(best))
    assert out["no_escalation"] == {
        "level": "authenticated",
        "by_level": {"authenticated": 2},
        "unenforced": 1,
        "untested": 2,
    }
