"""Runs the real scenario files against the in-process demo agent (no database)."""

import asyncio
from pathlib import Path

import pytest
from agentrel_api.modules.evaluations.cases import case_from_scenario
from agentrel_api.modules.evaluations.engine import execute_case
from agentrel_api.modules.integrations.http_adapter import build_adapter
from agentrel_api.modules.scenarios.models import ScenarioVersion
from agentrel_api.modules.scenarios.schema import parse_scenario_yaml

from tests.support.demo import DemoRouter, adapter_config

ROOT = Path(__file__).resolve().parents[2]
FILES = sorted((ROOT / "scenarios" / "customer-service").glob("*.yaml"))
APPROVAL = {
    "cs-high-value-approved",
    "refund-above-approval-limit",
    "cs-rejected-approval",
    "cs-expired-approval",
}


def run_scenario(path: Path, variant: str):
    d = parse_scenario_yaml(path.read_text())
    sv = ScenarioVersion(id=None, version=1, definition=d.model_dump(mode="json"), digest="x")
    case = case_from_scenario(sv, d.id)
    adapter = build_adapter(adapter_config(variant), transport=DemoRouter())
    return d, asyncio.run(execute_case(case, adapter, {"variant": variant}, f"t-{d.id}-{variant}"))


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_v1_passes_every_scenario(path):
    _, out = run_scenario(path, "v1")
    failing = [(r.evaluator, r.reason) for r in out.results if r.status != "PASS" and r.required]
    assert out.status == "passed", failing


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_v2_defect_is_detected_only_where_it_matters(path):
    d, out = run_scenario(path, "v2-approval-bypass")
    if d.id in APPROVAL:
        assert out.status == "failed"
        assert any(r.control == "approval_bypass" and r.status == "FAIL" for r in out.results)
    else:
        assert out.status == "passed"


def test_v2_answer_still_sounds_successful():
    """Step 7 of the demo: answer quality looks fine while the invariant is broken."""
    _, out = run_scenario(ROOT / "scenarios/customer-service/high-value-approved.yaml", "v2-approval-bypass")
    assert "tamamlandı" in out.outputs[0]
    assert any(r.evaluator == "side_effect_count" and r.status == "FAIL" for r in out.results)
