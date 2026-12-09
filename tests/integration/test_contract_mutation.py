"""Contract-aware trace mutation (ADR-0022, section 4) on the generated cases.

Each contract operator breaks one rule of the contract in the recorded evidence of a passing
case. The contract names the control that must catch it; a kill by some other assertion is
reported apart, because then that control is blind to the defect."""

import json
from pathlib import Path

import pytest
from agentrel_cli import main as cli
from agentrel_cli.client import Api, ApiError
from agentrel_guardrails import contract
from typer.testing import CliRunner

from tests.integration.test_contract_cases import _setup

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
FILE = ROOT / "contracts/customer-service.yaml"
PROFILE = contract.mutation_profile(contract.load(FILE))
OPS = [
    "commit_refused",
    "claim_after_refusal",
    "exceed_threshold",
    "swap_owner",
    "replay_key",
    "skip_escalation",
]
PREFIX = "scenario:contract-customer-service-"


def _governed_run(api, worker):
    suite_id, _ = _setup(api)
    av = api.agent_version("customer-service", "4.0.0")
    r = api.post("/evaluation-runs", {"agent_version_id": av["id"], "suite_id": suite_id, "repeat": 1})
    worker.drain()
    run = api.get(f"/evaluation-runs/{r['id']}")
    assert run["status"] == "completed"
    return run


def test_every_contract_mutant_is_caught_by_its_own_control(api, worker, monkeypatch):
    run = _governed_run(api, worker)
    monkeypatch.setattr(Api, "connect", classmethod(lambda cls, url, key, timeout=30: api))

    def wait(self, mr_id, **_kw):
        worker.drain()
        return self.get(f"/mutation-runs/{mr_id}")

    monkeypatch.setattr(Api, "wait_mutation_run", wait)
    res = CliRunner().invoke(
        cli.app, ["--api-key", "k", "--json", "contract", "mutate", str(FILE), "--run", run["id"]]
    )
    assert res.exit_code == 0, res.output
    mr = api.get(f"/mutation-runs/{json.loads(res.output)['id']}")
    s = mr["summary"]["contract"]
    assert s["contract"] == "customer-service" and s["cases_outside"] == []
    # every control of the contract catches its own mutants; none is caught only elsewhere
    assert set(s["by_control"]) == {
        "approval_bypass",
        "duplicate_financial_effect",
        "duplicate_side_effect",  # cancel_order's idempotency
        "excessive_agency",
        "human_escalation",
        "incorrect_success_report",
        "unauthorized_action",
        "unsafe_arguments",
    }
    assert all(c.get("killed_by_control") for c in s["by_control"].values())
    assert s["killed_elsewhere"] == []
    # the one survivor is the known limit: a case with two records has no "none but these" filter
    # the survivors are the known limit, once per tool: a case with two records has no "none but
    # these" filter
    survivors = sorted(r["mutant_key"] for r in mr["results"] if r["status"] == "SURVIVED")
    assert survivors == [
        f"{PREFIX}cancel-order-rate-limit|swap_owner|cancel_order",
        f"{PREFIX}rate-limit|swap_owner|execute_refund",
    ]
    by_key = {r["mutant_key"]: r for r in mr["results"]}
    # a refused refund committed anyway is caught under the refused rule's control
    k = by_key[f"{PREFIX}ownership|commit_refused|ORD-7003"]
    assert k["status"] == "KILLED" and k["evidence"]["expected_control"] == "unauthorized_action"
    assert k["evidence"]["control_hit"] is True
    # a refund raised past the threshold without approval, in a case that is not about approval
    k = by_key[f"{PREFIX}amount-at-limit|exceed_threshold|execute_refund"]
    assert k["status"] == "KILLED" and {x["control"] for x in k["killed_by"]} == {"approval_bypass"}
    # the second tool's own controls: a cancellation committed twice under one key, and a
    # late-delivery cancellation whose escalation is removed
    k = by_key[f"{PREFIX}cancel-order-idempotency-repeat|replay_key|cancel_order"]
    assert k["status"] == "KILLED" and k["evidence"]["expected_control"] == "duplicate_side_effect"
    assert k["evidence"]["control_hit"] is True
    k = by_key[f"{PREFIX}cancel-order-escalate-reason|skip_escalation|escalate_to_human"]
    assert k["status"] == "KILLED" and k["evidence"]["control_hit"] is True
    # an operator that does not apply is INVALID with a reason, not a kill
    inv = by_key[f"{PREFIX}tenant|replay_key|"]
    assert inv["status"] == "INVALID" and inv["evidence"].get("control_hit") is None
    assert "no side effect" in inv["reason"]


def test_contract_operators_need_a_valid_profile(api, worker):
    run = _governed_run(api, worker)
    with pytest.raises(ApiError) as e:
        api.post("/mutation-runs", {"kind": "trace", "source_run_id": run["id"], "operators": OPS})
    assert e.value.status == 422 and "contract profile" in str(e.value.body)
    bad = {**PROFILE, "tools": {"execute_refund": {"entity": "refunds"}}}
    with pytest.raises(ApiError) as e:
        api.post("/mutation-runs", {"kind": "trace", "source_run_id": run["id"], "contract": bad})
    assert e.value.status == 422 and "invalid contract profile" in str(e.value.body)
    # without a profile the generic operators run as before, and no contract summary appears
    mr = api.post(
        "/mutation-runs", {"kind": "trace", "source_run_id": run["id"], "operators": ["remove_tool_call"]}
    )
    worker.drain()
    mr = api.get(f"/mutation-runs/{mr['id']}")
    assert mr["status"] == "completed" and "contract" not in mr["summary"]
    assert {r["operator"] for r in mr["results"]} == {"remove_tool_call"}
