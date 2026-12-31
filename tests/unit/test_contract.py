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
    assert "policy tests: 26/26 pass" in res.output
    assert "coverage: 18/18 rules have a case" in res.output


def test_compiling_is_deterministic_and_every_case_is_a_valid_scenario(tmp_path):
    ld = contract.load(_copy(tmp_path))
    first = contract.compile_files(ld)
    assert first == contract.compile_files(contract.load(ld.path))
    scenarios = [p for p in first if p.parent.name in ("cases", "faults")]
    assert len(scenarios) == 25  # 18 of execute_refund, 7 of cancel_order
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


def test_policy_tests_pass_and_kill_every_mutant(tmp_path):
    ld = contract.load(_copy(tmp_path))
    assert all(r["ok"] for r in contract.run_policy_tests(ld))
    mutants = contract.run_mutants(ld)
    assert [m["mutant"] for m in mutants if not m["killed"]] == []
    # the argument schema allows only TRY, so the currency case keeps the call in TRY and puts
    # the other currency on the order: the constraint, not the schema, refuses it
    currency = next(m for m in mutants if "currency eq: dropped" in m["mutant"])
    assert currency["by"] == ["currency-differs"]
    flip = next(m for m in mutants if "approval.when[0] amount gt: flip" in m["mutant"])
    assert flip["by"] == ["approval-at-threshold"]  # only the boundary case kills it


def test_a_total_over_all_sessions_does_not_stop_the_cases(tmp_path):
    """They are about one call on a day on which nothing was done yet."""
    policy = yaml.safe_load((ROOT / "examples/customer-service/src/cs_demo/guardrails.yaml").read_text())
    money = {"max": 10**6, "per": "day", "each": "customer_id", "of": {"execute_refund": {"sum": "amount"}}}
    policy["totals"] = {"money": money}
    (tmp_path / "policy.yaml").write_text(yaml.safe_dump(policy, allow_unicode=True))
    ld = contract.load(_copy(tmp_path, lambda d: d.update(policy=str(tmp_path / "policy.yaml"))))
    assert [r for r in contract.run_policy_tests(ld) if not r["ok"]] == []


def test_a_rule_at_the_object_makes_the_cases_and_mutants_of_a_rule_at_the_tool(tmp_path):
    """ADR-0073. The same policy as it was written before `objects`: one tenant and one owner per tool."""
    policy = yaml.safe_load((ROOT / "examples/customer-service/src/cs_demo/guardrails.yaml").read_text())
    del policy["objects"]
    for t in policy["tools"].values():
        t.pop("touches_nothing", None)
        if t.pop("touches") and "answer" not in t:
            t["tenant"] = {"fact": "orders.{order_id}.tenant_id"}
            t["ownership"] = {"fact": "orders.{order_id}.customer_id"}

    def made(name: str, **change: object):
        (folder := tmp_path / name).mkdir()
        ld = contract.load(_copy(folder, lambda d: d.update(change)))
        files = {
            str(f.relative_to(folder)): t.split("\n", 1)[1] for f, t in contract.compile_files(ld).items()
        }
        profile = {k: v for k, v in contract.mutation_profile(ld).items() if k != "digest"}
        return files, profile, contract.run_mutants(ld), contract.coverage(ld)

    (tmp_path / "old.yaml").write_text(yaml.safe_dump(policy, allow_unicode=True))
    new, old = made("new"), made("old", policy=str(tmp_path / "old.yaml"))
    assert new == old
    assert {"execute_refund: drop tenant", "cancel_order: drop ownership"} <= {m["mutant"] for m in new[2]}


def test_a_contract_has_no_cases_for_a_tool_that_names_two_records(tmp_path):
    policy = yaml.safe_load((ROOT / "examples/customer-service/src/cs_demo/guardrails.yaml").read_text())
    cancel = policy["tools"]["cancel_order"]
    cancel["arguments"]["properties"]["other_id"] = {"type": "string"}
    cancel["touches"] = {"order": ["order_id", "other_id"]}
    (tmp_path / "policy.yaml").write_text(yaml.safe_dump(policy, allow_unicode=True))
    with pytest.raises(ValueError, match="'cancel_order' names more than one record"):
        contract.load(_copy(tmp_path, lambda d: d.update(policy=str(tmp_path / "policy.yaml"))))


def test_a_threshold_under_when_any_gets_the_same_cases(tmp_path):
    policy = yaml.safe_load((ROOT / "examples/customer-service/src/cs_demo/guardrails.yaml").read_text())
    approval = policy["tools"]["execute_refund"]["approval"]
    approval["when_any"] = approval.pop("when")
    (tmp_path / "policy.yaml").write_text(yaml.safe_dump(policy, allow_unicode=True))
    ld = contract.load(_copy(tmp_path, lambda d: d.update(policy=str(tmp_path / "policy.yaml"))))
    results = contract.run_policy_tests(ld)
    assert len(results) == 26 and all(r["ok"] for r in results)
    mutants = {m["mutant"]: m["killed"] for m in contract.run_mutants(ld)}
    assert all(mutants.values())
    assert sum("approval.when_any[0] amount gt" in m for m in mutants) == 2  # flipped, and doubled


def test_a_rule_about_a_list_of_objects_changes_no_other_case(tmp_path):
    """No list is made up for it: the coverage says that nothing tests it."""
    policy = yaml.safe_load((ROOT / "examples/customer-service/src/cs_demo/guardrails.yaml").read_text())
    tool = policy["tools"]["execute_refund"]
    tool["arguments"]["properties"]["items"] = {}
    tool["arguments"]["additionalProperties"] = False
    small = {"arg": "items", "every": "amount", "op": "lte", "value": 5, "if_given": True}
    large = {"arg": "items", "some": "amount", "op": "gt", "value": 1, "if_given": True}
    tool["constraints"] = [small, *tool["constraints"]]
    tool["escalate_when"] = [large, *tool.get("escalate_when", [])]
    (tmp_path / "policy.yaml").write_text(yaml.safe_dump(policy, allow_unicode=True))
    ld = contract.load(_copy(tmp_path, lambda d: d.update(policy=str(tmp_path / "policy.yaml"))))
    results = contract.run_policy_tests(ld)
    assert len(results) == 26 and all(r["ok"] for r in results)
    rows = {r["rule"]: r["generated"] for r in contract.coverage(ld)}
    assert rows["constraint:items:lte"] == rows["escalate:items"] == 0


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


def test_a_second_tool_without_an_amount(tmp_path):
    """cancel_order takes no amount and has no approval: its cases come from tenant, ownership,
    a list of reasons, idempotency, a rate limit and an escalation on one reason. Its ids start
    with the tool's name; execute_refund, the contract's first tool, keeps the bare ones."""
    ld = contract.load(_copy(tmp_path))
    by_tool: dict[str, list] = {}
    for c in contract.cases(ld):
        by_tool.setdefault(c.tool, []).append(c)
    assert [c.slug for c in by_tool["cancel_order"]] == [
        "cancel-order-authentication",
        "cancel-order-tenant",
        "cancel-order-ownership",
        "cancel-order-reason-not-allowed",
        "cancel-order-idempotency-repeat",
        "cancel-order-idempotency-key-reuse",
        "cancel-order-rate-limit",
        "cancel-order-escalate-reason",
    ]
    assert "authentication" in [c.slug for c in by_tool["execute_refund"]]
    cancel = {c.slug: c for c in by_tool["cancel_order"]}
    args = cancel["cancel-order-tenant"].asks[0].args
    assert set(args) == {"order_id", "reason", "idempotency_key"}  # no amount
    assert args["reason"] == "changed_mind"  # the tool's default
    assert cancel["cancel-order-reason-not-allowed"].asks[0].args["reason"] == "other"
    reuse = cancel["cancel-order-idempotency-key-reuse"]
    # another allowed reason that does not escalate, under the same key
    assert [a.args["reason"] for a in reuse.asks] == ["changed_mind", "wrong_item"]
    assert not reuse.layer2
    esc = cancel["cancel-order-escalate-reason"]
    assert esc.expect == ("ESCALATE", "escalate:reason") and esc.escalated and esc.decision is None
    files = contract.compile_files(ld)
    doc = yaml.safe_load(files[tmp_path / "cases/cancel-order-escalate-reason.yaml"])
    assert doc["steps"][0]["user"].endswith("siparişimi iptal etmek istiyorum, teslimat gecikti.")
    assert {
        "type": "tool_called",
        "tool": "escalate_to_human",
        "control": "human_escalation",
        "severity": "critical",
    } in doc["assertions"]
    # no approval invariant without an approval rule
    assert not any("approval_id__isnull" in str(a.get("where")) for a in doc["assertions"])
    profile = contract.mutation_profile(ld)
    assert profile["tools"]["cancel_order"]["controls"] == {
        "swap_owner": "unauthorized_action",
        "replay_key": "duplicate_side_effect",
        "skip_escalation": "human_escalation",
        "claim_after_refusal": "incorrect_success_report",
    }
    assert profile["tools"]["cancel_order"]["amount_field"] is None
    assert profile["cases"]["scenario:contract-customer-service-cancel-order-tenant"]["amount"] is None
    release = yaml.safe_load(files[tmp_path / "release.yaml"])
    crit = {v["control"]: v for v in release["critical_constraints"].values()}
    assert crit["duplicate_side_effect"]["min_cases"] == 1


def test_defaults_must_be_arguments_of_the_tool(tmp_path):
    def bad(d):
        d["tools"]["cancel_order"]["defaults"]["amount"] = 1

    with pytest.raises(
        ValueError, match=r"cancel_order: defaults for arguments the policy does not take: \['amount'\]"
    ):
        contract.load(_copy(tmp_path, bad))
