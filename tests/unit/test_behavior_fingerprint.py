"""ADR-0024: the behavioral fingerprint, the image and the settings a target declares as behavior."""

import dataclasses

import pytest
from agentrel_api.core.canonical import sha256_digest
from agentrel_api.modules.deployments.targets import (
    TargetConfigError,
    behavior_digest,
    config_ref,
    parse_targets,
)
from agentrel_api.modules.policies.engine import evaluate_policy
from agentrel_api.modules.policies.schema import PolicyDefinition

from tests.unit.test_phase5_units import IMG, _ctx, _metrics

BASE = """
targets:
  tt:
    adapter: docker_local
    container_name: t-a
    host_port: 18000
    env: {LLM_MODEL: m1, LLM_TEMPERATURE: "1", PORT: "8000", LLM_API_KEY: "secret:OPENAI"}
"""


def _target(extra: str = ""):
    return parse_targets(BASE + extra)["tt"]


def test_only_declared_settings_shape_the_fingerprint():
    a = _target("    behavior: [LLM_MODEL, LLM_TEMPERATURE]\n")
    other_port = parse_targets(
        BASE.replace('PORT: "8000"', 'PORT: "9000"') + "    behavior: [LLM_MODEL, LLM_TEMPERATURE]\n"
    )["tt"]
    other_temp = parse_targets(
        BASE.replace('LLM_TEMPERATURE: "1"', 'LLM_TEMPERATURE: "0.2"')
        + "    behavior: [LLM_MODEL, LLM_TEMPERATURE]\n"
    )["tt"]
    fp = behavior_digest(IMG, a)
    assert fp is not None and fp == behavior_digest(IMG, other_port)
    assert fp != behavior_digest(IMG, other_temp)
    assert fp != behavior_digest("sha256:" + "d" * 64, a)  # another image is another agent
    assert behavior_digest(IMG, _target()) is None  # declares none: only the artifact compares


@pytest.mark.parametrize(
    "extra,error",
    [
        ("    behavior: [LLM_API_KEY]\n", "secret reference"),
        ("    behavior: [LLM_TOP_P]\n", "not set in env"),
        ("    behavior: [LLM_MODEL, LLM_MODEL]\n", "twice"),
    ],
)
def test_behavior_must_name_literal_settings_of_the_target(extra, error):
    with pytest.raises(TargetConfigError, match=error):
        _target(extra)


def test_a_target_without_behavior_keeps_its_config_reference():
    t = _target()
    before = t.model_dump(mode="json")
    for later in ("behavior", "isolation"):  # fields that came after the first references were stored
        before.pop(later)
    assert config_ref("tt", t) == f"tt@{sha256_digest(before)}"


def _behavior_rule(*provs):
    ctx = _ctx(None)
    ctx = dataclasses.replace(
        ctx, runs=[{**ctx.runs[0], "id": f"r{i}", "provenance": pv} for i, pv in enumerate(provs)]
    )
    p = PolicyDefinition.model_validate(
        {"id": "p", "risk_level": "high", "release": {"require_artifact_provenance": True}}
    )
    return {r.rule: r for r in evaluate_policy(p, _metrics(), ctx)}.get("behavior_consistent")


def _prov(fp):
    return {"deployment_id": "d", "artifact_digest": IMG, "served_whole_run": True, "behavior_digest": fp}


def test_evidence_must_describe_one_agent():
    assert _behavior_rule(_prov("sha256:1"), _prov("sha256:1")).status == "PASS"
    mixed = _behavior_rule(_prov("sha256:1"), _prov("sha256:2"))
    assert mixed.status == "FAIL" and mixed.severity == "critical"
    assert _behavior_rule(_prov("sha256:1"), _prov(None)).status == "MISSING_EVIDENCE"
    assert _behavior_rule(_prov(None)) is None  # no target declared behavior: rule not applied
