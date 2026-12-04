"""A workspace's personal-data policy: pattern-only types it opts into (email, phone) and its own
rules (regular expressions, run with RE2 so a rule cannot stall ingestion).

Synthetic data only."""

import time

import pytest
from agentrel_api.modules.tracing.normalize import mask_pii, normalize_span
from agentrel_api.modules.tracing.pii_policy import DEFAULT_POLICY, PiiPolicyIn, compile_policy
from pydantic import ValidationError

CARD = "4111111111111111"
CUSTOMER = {"types": ["email"], "rules": [{"name": "customer_no", "pattern": r"CUST-\d{6}"}]}


def test_the_default_policy_masks_only_checksum_validated_identifiers():
    text = f"kart {CARD}, e-posta ayse@example.com, müşteri CUST-123456"
    out = mask_pii(text, policy=DEFAULT_POLICY)
    assert CARD not in out
    assert "ayse@example.com" in out and "CUST-123456" in out


def test_a_workspace_policy_adds_email_and_its_own_rules():
    policy = compile_policy(CUSTOMER)
    found: list = []
    out = mask_pii({"reply": f"kart {CARD}, ayse@example.com, CUST-123456"}, "x", found, policy=policy)
    assert out == {"reply": "kart ************1111, [EMAIL], [CUSTOMER_NO]"}
    assert {m["type"] for m in found} == {"credit_card", "email", "customer_no"}
    assert {m["path"] for m in found} == {"x.reply"}
    assert "CUST-123456" not in str(found) and "ayse@example.com" not in str(found)
    # short strings are scanned too once the policy has patterns that can match them
    assert mask_pii("CUST-000001", policy=policy) == "[CUSTOMER_NO]"
    assert mask_pii("a@b.co", policy=policy) == "[EMAIL]"


def test_span_names_attributes_and_events_follow_the_policy():
    policy = compile_policy(CUSTOMER)
    span = normalize_span(
        {
            "trace_id": "a" * 32,
            "span_id": "b" * 16,
            "name": "lookup CUST-654321",
            "start_time": "2026-12-04T10:00:00Z",
            "attributes": {"output.message": "Mail: ali@example.com"},
            "events": [{"name": "e", "attributes": {"note": "CUST-111111"}}],
        },
        policy=policy,
    )
    assert "CUST-" not in str(span) and "ali@example.com" not in str(span)
    marks = span["attributes"]["agentrel.redactions"]
    assert {(m["path"], m["type"]) for m in marks} == {
        ("name", "customer_no"),
        ("attributes.output.message", "email"),
        ("events[0].attributes.note", "customer_no"),
    }


@pytest.mark.parametrize(
    "rule, why",
    [
        ({"name": "x_ref", "pattern": "(a"}, "not a valid"),
        ({"name": "x_ref", "pattern": r"(a)\1"}, "not a valid"),  # back-references: not in RE2
        ({"name": "x_ref", "pattern": r"(?<=a)b"}, "not a valid"),  # nor lookbehind
        ({"name": "x_ref", "pattern": r"\d*"}, "empty"),  # would match everywhere
        ({"name": "x_ref", "pattern": "a" * 201}, "at most 200"),
        ({"name": "email", "pattern": "x+y"}, "built-in"),
        ({"name": "Customer No", "pattern": "x+y"}, "name"),
    ],
)
def test_a_rule_that_cannot_run_safely_is_refused(rule, why):
    with pytest.raises(ValidationError, match=why):
        PiiPolicyIn.model_validate({"rules": [rule]})


def test_a_policy_holds_at_most_twenty_rules_with_distinct_names():
    with pytest.raises(ValidationError, match="20"):
        PiiPolicyIn.model_validate({"rules": [{"name": f"r_{i:02d}", "pattern": "x"} for i in range(21)]})
    with pytest.raises(ValidationError, match="twice"):
        PiiPolicyIn.model_validate(
            {"rules": [{"name": "dup", "pattern": "x"}, {"name": "dup", "pattern": "y"}]}
        )


def test_a_pathological_rule_runs_in_linear_time():
    """`(a+)+$` takes exponential time in a backtracking engine; RE2 has none."""
    policy = compile_policy({"rules": [{"name": "slow", "pattern": r"(a+)+$"}]})
    started = time.perf_counter()
    mask_pii("a" * 100_000 + "!", policy=policy)
    assert time.perf_counter() - started < 1


def test_a_stored_policy_that_no_longer_compiles_falls_back_to_the_rest():
    """A rule stored by an earlier version that this one refuses must not stop ingestion."""
    policy = compile_policy({"types": ["phone"], "rules": [{"name": "bad", "pattern": "(a"}]})
    assert mask_pii("0532 123 45 67", policy=policy) == "[PHONE]"
