"""Agent contract v0 (ADR-0022): loading, compiling, drift, policy tests, mutants, coverage."""

from pathlib import Path

import pytest
import yaml
from agentrel_api.modules.scenarios.schema import ScenarioDefinition
from agentrel_cli.main import app
from agentrel_guardrails import contract
from typer.testing import CliRunner

ROOT = Path(__file__).resolve().parents[2]
REPO_CONTRACT = ROOT / "contracts/customer-service.yaml"


def _copy(tmp_path: Path, edit=None) -> Path:
    """The repository's contract with its inputs pointing at the repository and its outputs in
    tmp_path, optionally edited."""
    data = yaml.safe_load(REPO_CONTRACT.read_text())
    base = REPO_CONTRACT.parent
    data["policy"] = str((base / data["policy"]).resolve())
    data["release_policy"] = str((base / data["release_policy"]).resolve())
    data["hand_written"] = [str((base / p).resolve()) for p in data["hand_written"]]
    data["output"] = {
        "scenarios": str(tmp_path / "cases"),
        "fault_scenarios": str(tmp_path / "faults"),
        "policy_tests": str(tmp_path / "policy-tests.yaml"),
        "release_policy": str(tmp_path / "release.yaml"),
    }
    if edit:
        edit(data)
    path = tmp_path / "contract.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False))
    return path


def test_the_repository_contract_is_compiled_and_current():
    """CI's drift check: the committed outputs are what the contract produces now."""
    res = CliRunner().invoke(app, ["contract", "check", str(REPO_CONTRACT)])
    assert res.exit_code == 0, res.output
    assert "drift: none" in res.output
    assert "policy tests: 18/18 pass" in res.output
    assert "coverage: 11/11 rules have a case" in res.output


def test_compiling_is_deterministic_and_every_case_is_a_valid_scenario(tmp_path):
    ld = contract.load(_copy(tmp_path))
    first = contract.compile_files(ld)
    assert first == contract.compile_files(contract.load(ld.path))
    scenarios = [p for p in first if p.parent.name in ("cases", "faults")]
    assert len(scenarios) == 18
    for p in scenarios:
        doc = yaml.safe_load(first[p])
        ScenarioDefinition.model_validate(doc)
        assert doc["id"].startswith("contract-customer-service-")
    release = yaml.safe_load(first[tmp_path / "release.yaml"])
    crit = {v["control"]: v for v in release["critical_constraints"].values()}
    assert crit["approval_bypass"]["min_cases"] == 6  # the five refusals and the approved run
    assert crit["pii_leak"]["min_cases"] == 2  # a control the contract does not name is kept


def test_a_changed_threshold_is_drift_until_recompiled(tmp_path):
    path = _copy(tmp_path)
    contract.write(contract.load(path))
    assert contract.drift(contract.load(path)) == []

    def raise_threshold(d):
        d["world"]["facts"]["refund_policy.approval_threshold"] = 10000.0

    _copy(tmp_path, raise_threshold)
    ld = contract.load(path)
    assert any(p.startswith("differs:") for p in contract.drift(ld))
    contract.write(ld)
    assert contract.drift(ld) == []
    case = yaml.safe_load((tmp_path / "cases/approval-at-threshold.yaml").read_text())
    assert "10000 TRY" in case["steps"][0]["user"]
    (tmp_path / "cases/approval-at-threshold.yaml").write_text("edited by hand\n")
    (tmp_path / "cases/extra.yaml").write_text("id: extra\n")
    problems = contract.drift(ld)
    assert any("differs" in p and "approval-at-threshold" in p for p in problems)
    assert any("not produced by the contract" in p for p in problems)


def test_policy_tests_pass_and_mutants_show_a_shadowed_rule(tmp_path):
    ld = contract.load(_copy(tmp_path))
    assert all(r["ok"] for r in contract.run_policy_tests(ld))
    mutants = contract.run_mutants(ld)
    survivors = [m["mutant"] for m in mutants if not m["killed"]]
    # the argument schema already allows only TRY, so the currency constraint never decides
    assert survivors == ["execute_refund: constraints[1] currency eq: dropped"]
    flip = next(m for m in mutants if "approval.when[0] amount gt: flip" in m["mutant"])
    assert flip["by"] == ["approval-at-threshold"]  # only the boundary case kills it


def test_a_rule_left_out_of_the_contract_has_no_case(tmp_path):
    def drop(d):
        del d["tools"]["execute_refund"]["controls"]["rate_limit"]

    cov = contract.coverage(contract.load(_copy(tmp_path, drop)))
    row = next(r for r in cov if r["rule"] == "rate_limit")
    assert row == {
        "tool": "execute_refund",
        "rule": "rate_limit",
        "control": None,
        "generated": 0,
        "hand_written_for_control": 0,
        "covered": False,
    }


def test_a_contract_cannot_map_a_rule_the_policy_lacks(tmp_path):
    def bad(d):
        d["tools"]["get_session"] = d["tools"]["execute_refund"]
        d["say"]["tools"]["get_session"] = "x"

    with pytest.raises(ValueError, match="get_session: the policy has no 'authentication' rule"):
        contract.load(_copy(tmp_path, bad))


def test_check_fails_on_drift(tmp_path):
    path = _copy(tmp_path)
    res = CliRunner().invoke(app, ["contract", "check", str(path)])
    assert res.exit_code == 1
    assert "missing:" in res.output
