"""Release attestations (ADR-0025): what `verify` accepts and refuses, without a platform."""

import base64

import pytest
from agentrel_guardrails import attestation as att
from agentrel_guardrails.receipts import public_key_b64, sign

KEY = att.private_key(base64.b64encode(bytes(range(32))).decode())
KEYS = {"k1": KEY.public_key()}
IMAGE = "sha256:" + "e" * 64


def _signed(**predicate) -> dict:
    base = {"decision": "PASS", "reason": "all rules passed", "behavior": {"evaluated": {}, "runsWithout": 0}}
    return att.sign_statement(att.statement("cs@1.0.0", IMAGE, {**base, **predicate}), "k1", KEY)


def test_a_pass_about_this_artifact_verifies():
    v = att.verify(_signed(), KEYS, artifact_digest=IMAGE)
    assert v.ok and v.key_id == "k1" and v.statement["subject"][0]["digest"] == {"sha256": "e" * 64}


@pytest.mark.parametrize(
    ("behavior", "problem"),
    [
        ({"evaluated": {"sha256:b": {}, "sha256:c": {}}, "runsWithout": 0}, "2 behavioral fingerprints"),
        ({"evaluated": {"sha256:b": {}}, "runsWithout": 1}, "1 evaluation runs do not show"),
        ({"evaluated": {}, "runsWithout": 2}, "it shows no behavior"),
        ({"evaluated": {"sha256:c": {}}, "runsWithout": 0}, "it ran with sha256:c"),
    ],
)
def test_behavior_is_held_to_the_rule_a_gated_deployment_uses(behavior, problem):
    """ADR-0024's `behavior_tested`: exactly this fingerprint, and every run shows one."""
    v = att.verify(_signed(behavior=behavior), KEYS, artifact_digest=IMAGE, behavior_digest="sha256:b")
    assert not v.ok and any(problem in p for p in v.problems), v.problems


def test_a_check_that_leaves_out_the_artifact_is_refused():
    """A signature says the platform decided about some artifact, not that it is this one."""
    v = att.verify(_signed(), KEYS)
    assert not v.ok and "no artifact to compare" in v.problems[0]


def test_a_check_that_leaves_out_tested_behavior_is_refused():
    v = att.verify(
        _signed(behavior={"evaluated": {"sha256:b": {}}, "runsWithout": 0}), KEYS, artifact_digest=IMAGE
    )
    assert not v.ok and v.problems == [
        "no behavior to compare: the evidence ran with sha256:b; give the fingerprint the artifact runs with"
    ]
    # evidence with no declared behavior needs none
    assert att.verify(_signed(), KEYS, artifact_digest=IMAGE).ok


def test_signature_only_says_what_it_checked():
    v = att.verify(
        _signed(behavior={"evaluated": {"sha256:b": {}}, "runsWithout": 0}), KEYS, signature_only=True
    )
    assert v.ok and v.scope == "signature"
    assert att.verify(_signed(), KEYS, artifact_digest=IMAGE).scope == "deployment"
    # a signature that does not verify fails either way
    other = {"k1": att.private_key("A" * 43 + "=").public_key()}
    assert not att.verify(_signed(), other, signature_only=True).ok


def test_a_statement_of_another_kind_is_not_a_release():
    stmt = att.statement("cs@1.0.0", IMAGE, {"decision": "PASS"})
    stmt["predicateType"] = "https://slsa.dev/provenance/v1"
    v = att.verify(att.sign_statement(stmt, "k1", KEY), KEYS, signature_only=True)
    assert v.problems == ["not a release decision statement"]


def test_an_envelope_of_another_payload_type_is_refused():
    other = sign("application/vnd.agentrel.tool-receipt+json", b"{}", "k1", KEY)
    assert "not application/vnd.in-toto+json" in att.verify(other, KEYS).problems[0]


def test_keys_are_id_equals_public_key():
    pub = public_key_b64(KEY)
    assert set(att.parse_keys(f"k1={pub}, k2={pub}")) == {"k1", "k2"}
    with pytest.raises(ValueError):
        att.parse_keys(pub)
    with pytest.raises(ValueError):
        att.private_key("c2hvcnQ=")


def test_the_fingerprint_is_the_platforms():
    """The verifier recomputes what `deployments.targets.behavior_digest` stores."""
    from agentrel_api.modules.deployments.targets import DockerLocalTarget, behavior_digest

    t = DockerLocalTarget.model_validate(
        {
            "adapter": "docker_local",
            "container_name": "tt-x",
            "host_port": 18999,
            "env": {"LLM_MODEL": "m1", "LLM_TEMPERATURE": "1", "PORT": "8000"},
            "behavior": ["LLM_TEMPERATURE", "LLM_MODEL"],
        }
    )
    assert att.behavior_digest(IMAGE, {"LLM_TEMPERATURE": "1", "LLM_MODEL": "m1"}) == behavior_digest(
        IMAGE, t
    )
