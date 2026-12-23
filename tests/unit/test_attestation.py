"""Release attestations (ADR-0025): what `verify` accepts and refuses, without a platform."""

import base64
from datetime import UTC, datetime, timedelta
from functools import partial

import pytest
from agentrel_guardrails import attestation as att
from agentrel_guardrails.receipts import public_key_b64, sign

KEY = att.private_key(base64.b64encode(bytes(range(32))).decode())
KEYS = {"k1": KEY.public_key()}
IMAGE = "sha256:" + "e" * 64
# whether a decision was withdrawn has its own tests, below
verify = partial(att.verify, ignore_withdrawals=True)


def _signed(**predicate) -> dict:
    base = {"decision": "PASS", "reason": "all rules passed", "behavior": {"evaluated": {}, "runsWithout": 0}}
    return att.sign_statement(att.statement("cs@1.0.0", IMAGE, {**base, **predicate}), "k1", KEY)


def test_a_pass_about_this_artifact_verifies():
    v = verify(_signed(), KEYS, artifact_digest=IMAGE)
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
    v = verify(_signed(behavior=behavior), KEYS, artifact_digest=IMAGE, behavior_digest="sha256:b")
    assert not v.ok and any(problem in p for p in v.problems), v.problems


def test_a_check_that_leaves_out_the_artifact_is_refused():
    """A signature says the platform decided about some artifact, not that it is this one."""
    v = verify(_signed(), KEYS)
    assert not v.ok and "no artifact to compare" in v.problems[0]


def test_a_check_that_leaves_out_tested_behavior_is_refused():
    v = verify(
        _signed(behavior={"evaluated": {"sha256:b": {}}, "runsWithout": 0}), KEYS, artifact_digest=IMAGE
    )
    assert not v.ok and v.problems == [
        "no behavior to compare: the evidence ran with sha256:b; give the fingerprint the artifact runs with"
    ]
    # evidence with no declared behavior needs none
    assert verify(_signed(), KEYS, artifact_digest=IMAGE).ok


def test_signature_only_says_what_it_checked():
    v = verify(_signed(behavior={"evaluated": {"sha256:b": {}}, "runsWithout": 0}), KEYS, signature_only=True)
    assert v.ok and v.scope == "signature"
    assert verify(_signed(), KEYS, artifact_digest=IMAGE).scope == "deployment"
    # a signature that does not verify fails either way
    other = {"k1": att.private_key("A" * 43 + "=").public_key()}
    assert not verify(_signed(), other, signature_only=True).ok


def test_a_statement_of_another_kind_is_not_a_release():
    stmt = att.statement("cs@1.0.0", IMAGE, {"decision": "PASS"})
    stmt["predicateType"] = "https://slsa.dev/provenance/v1"
    v = verify(att.sign_statement(stmt, "k1", KEY), KEYS, signature_only=True)
    assert v.problems == ["not a release decision statement"]


def test_an_envelope_of_another_payload_type_is_refused():
    other = sign("application/vnd.agentrel.tool-receipt+json", b"{}", "k1", KEY)
    assert "not application/vnd.in-toto+json" in verify(other, KEYS).problems[0]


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


# ------------------------------------------------------------------ withdrawn since (ADR-0037)

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
DECIDED = {
    "decidedAt": (NOW - timedelta(days=2)).isoformat(),
    "workspace": "acme",
    "verifier": {"id": "urn:acme"},
}


def _list(*withdrawn, key=KEY, key_id="k1", **changed):
    entries = [{"artifact": a, "id": i, "at": "2026-12-22T09:00:00+00:00"} for a, i in withdrawn]
    doc = {"version": 1, "issuer": "urn:acme", "workspace": "acme", "issuedAt": NOW.isoformat()}
    return att.sign_withdrawals({**doc, "withdrawn": entries, **changed}, key_id, key)


def _why(envelope, *, now=NOW, **predicate):
    stmt, _ = att.open_signed(_signed(**{**DECIDED, **predicate}), KEYS)
    return att.withdrawn(stmt, envelope, KEYS, now=now)


def test_a_withdrawn_artifact_does_not_pass():
    assert _why(_list()) is None
    assert _why(_list(("sha256:" + "a" * 64, "w1"))) is None  # another image
    assert "withdrawn on 2026-12-22" in _why(_list((IMAGE, "w1")))
    # let through again by a person who knew: the decision names that withdrawal, and only that one
    assert _why(_list((IMAGE, "w1")), withdrawal={"id": "w1"}) is None
    assert "withdrawn on" in _why(_list((IMAGE, "w2")), withdrawal={"id": "w1"})
    assert "withdrawn on" in _why(_list((IMAGE, "w1"), (IMAGE, "w2")), withdrawal={"id": "w1"})


@pytest.mark.parametrize(
    ("changed", "problem"),
    [
        ({"workspace": "other"}, "is for workspace 'other'"),
        ({"issuer": "urn:else"}, "is for issuer 'urn:else'"),
        ({"version": 2}, "version 2"),
        ({"issuedAt": (NOW - timedelta(days=8)).isoformat()}, "older than 7 days"),
        ({"issuedAt": (NOW - timedelta(days=3)).isoformat()}, "older than the decision"),
        ({"issuedAt": (NOW + timedelta(hours=1)).isoformat()}, "in the future"),
        ({"issuedAt": "2026-12-23T12:00:00"}, "no time zone"),
        ({"issuedAt": None}, "cannot be read"),
        ({"withdrawn": None}, "cannot be read"),
        ({"withdrawn": ["x"]}, "cannot be read"),
        ({"withdrawn": [{"artifact": IMAGE, "at": NOW.isoformat()}]}, "cannot be read"),
        ({"withdrawn": [{"artifact": "nonsense", "id": "w", "at": NOW.isoformat()}]}, "cannot be read"),
        ({"withdrawn": [{"artifact": 5, "id": "w", "at": NOW.isoformat()}]}, "cannot be read"),
    ],
)
def test_a_list_that_cannot_answer_is_no_answer(changed, problem):
    assert problem in _why(_list(**changed))


def test_a_list_from_somebody_else_is_no_answer():
    other = att.private_key(base64.b64encode(b"x" * 32).decode())
    assert "does not verify" in _why(_list(key=other))
    assert "not one you trust" in _why(_list(key=other, key_id="k2"))
    assert "not a DSSE envelope" in _why({})
    assert "payload type" in _why(_signed(**DECIDED))  # a decision is not a list
    # and a statement that does not say when or by whom it was made cannot be compared
    for missing in DECIDED:
        assert _why(_list(), **{missing: None})


def test_verify_asks_for_the_list():
    signed = _signed(**{**DECIDED, "decidedAt": datetime.now(UTC).isoformat()})
    fresh = {"issuedAt": (datetime.now(UTC) + timedelta(seconds=1)).isoformat()}
    v = att.verify(signed, KEYS, artifact_digest=IMAGE)
    assert not v.ok and "no list of withdrawals" in v.problems[0]
    assert att.verify(signed, KEYS, artifact_digest=IMAGE, withdrawals=_list(**fresh)).ok
    v = att.verify(signed, KEYS, artifact_digest=IMAGE, withdrawals=_list((IMAGE, "w1"), **fresh))
    assert not v.ok and "withdrawn on" in v.problems[0]
    # an empty file is a list that cannot answer, not a missing one
    assert "not a DSSE envelope" in verify(signed, KEYS, artifact_digest=IMAGE, withdrawals={}).problems[0]
    assert att.verify(signed, KEYS, signature_only=True).ok
    old = _list(issuedAt=(datetime.now(UTC) - timedelta(days=3)).isoformat())
    long_ago = _signed(**{**DECIDED, "decidedAt": "2026-01-01T00:00:00+00:00"})
    ask = partial(att.verify, long_ago, KEYS, artifact_digest=IMAGE, withdrawals=old)
    assert ask().ok and not ask(withdrawals_max_age=timedelta(days=2)).ok
