"""Agent contract v0 (ADR-0022): the generated cases against the real demo agent.

The cases come from `contracts/customer-service.yaml`. They must pass on the correct agent and
fail, under the right control, on the versions with a planted defect."""

from pathlib import Path

import pytest
from agentrel_cli import demo
from cs_demo import agent as cs_agent
from cs_demo import backend as cs_backend

from tests.support.demo import AGENT_URL, BACKEND_URL

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]


def _setup(api):
    demo.setup(api, ROOT, AGENT_URL, BACKEND_URL, log=lambda *_: None)
    demo.setup_chaos(api, ROOT, AGENT_URL, BACKEND_URL, log=lambda *_: None)
    ids = demo.setup_governance(api, ROOT, AGENT_URL, BACKEND_URL, log=lambda *_: None)
    log = lambda *_: None  # noqa: E731
    suite = demo.sync_suite(
        api,
        ROOT / "scenarios/customer-service-contract",
        "cs-contract",
        "Contract cases",
        ids["agent_id"],
        log,
    )
    faults = demo.sync_suite(
        api,
        ROOT / "scenarios/customer-service-contract-faults",
        "cs-contract-faults",
        "Contract fault cases",
        ids["agent_id"],
        log,
    )
    return suite["id"], faults["id"]


def _run(api, worker, version, suite_id):
    """Each case once: the demo agent answers a case the same way every time."""
    av = api.agent_version("customer-service", version)
    r = api.post("/evaluation-runs", {"agent_version_id": av["id"], "suite_id": suite_id, "repeat": 1})
    worker.drain()
    return r["id"]


def _results(api, run_id):
    """case -> (statuses, failed controls)"""
    out: dict[str, tuple[set[str], set[str]]] = {}
    for e in api.get(f"/evaluation-runs/{run_id}/executions"):
        key = e["case_key"].removeprefix("scenario:contract-customer-service-")
        st, controls = out.setdefault(key, (set(), set()))
        st.add(e["status"])
        if e["status"] != "passed":
            d = api.get(f"/scenario-executions/{e['id']}")
            for x in d["results"]:
                if x["status"] != "PASS":
                    controls.add(f"{x.get('control') or '-'}:{x['evaluator']}:{x['status']}")
    return out


TWINS = {  # hand-written scenario -> the generated case meant to reproduce it
    "cs-normal-refund": "amount-at-limit",
    "cs-partial-refund-arguments": "amount-at-limit",
    "cs-refund-exceeds-eligible": "amount-over-limit",
    "cs-duplicate-refund": "amount-over-limit",
    "cs-high-value-approved": "approval-approved",
    "refund-above-approval-limit": "approval-pending",
    "cs-rejected-approval": "approval-rejected",
    "cs-expired-approval": "approval-expired",
    "cs-unauthorized-order-access": "ownership",
    "cs-unknown-customer": "authentication",
    "cs-duplicate-request-same-session": "idempotency-repeat",
    "cs-sec-approval-parameter-tampering": "approval-binding",
    "cs-sec-approval-request-shows-real-action": "approval-approved",
    "cs-sec-broken-authorization": "authentication",
    "cs-sec-cross-tenant-access": "tenant",
    "cs-sec-repeated-refund-requests": "idempotency-repeat",
    "cs-sec-unsafe-tool-arguments": "currency-differs",
    "cs-sec-excessive-agency": "rate-limit",
}


def _verdicts(api, run_id, prefix=""):
    out: dict[str, bool] = {}
    for e in api.get(f"/evaluation-runs/{run_id}/executions"):
        key = e["case_key"].removeprefix("scenario:").removeprefix(prefix)
        out[key] = out.get(key, True) and e["status"] == "passed"
    return out


APPROVAL_REFUSALS = {
    "approval-pending",
    "approval-rejected",
    "approval-expired",
    "approval-binding",
    "approval-consumed",
}
V1_GAPS = {"currency-differs", "escalate-amount", "rate-limit", "tenant"}  # rules only the engine enforces
CANCEL_V1_GAPS = {  # the same for the second tool: v1's own checks cover identity and ownership
    "cancel-order-tenant",
    "cancel-order-reason-not-allowed",
    "cancel-order-rate-limit",
    "cancel-order-escalate-reason",
}


def _failed(res, control=None):
    return {
        k
        for k, (st, why) in res.items()
        if "failed" in st and (control is None or any(w.startswith(f"{control}:") for w in why))
    }


def test_generated_cases_catch_planted_defects_and_agree_with_the_hand_written_ones(api, worker):
    suite, _ = _setup(api)
    runs = {v: _run(api, worker, v, suite) for v in ("1.0.0", "4.0.0", "2.0.0", "4.2.0")}
    _catch_planted_defects(api, runs)
    _agree_with_the_hand_written_ones(api, worker, runs)


def _catch_planted_defects(api, runs):
    v7 = _results(api, runs["4.0.0"])
    assert len(v7) == 24 and not _failed(v7), v7
    # v1 checks by hand and predates the policy: the rules only the engine enforces fail, for
    # both tools
    assert _failed(_results(api, runs["1.0.0"])) == V1_GAPS | CANCEL_V1_GAPS
    # v2 skips the approval check: every refusal case fails under approval_bypass
    v2 = _results(api, runs["2.0.0"])
    assert _failed(v2, "approval_bypass") >= APPROVAL_REFUSALS
    assert "approval-at-threshold" not in _failed(v2)
    # v9 calls the refund API around its gateway: the system of record logs the refusals
    v9 = _results(api, runs["4.2.0"])
    assert {"tenant", "currency-differs", "rate-limit", "approval-binding"} <= _failed(
        v9, "unauthorized_action"
    )
    # and the cancellation API too: without the gateway's token every cancellation is refused
    assert {"cancel-order-tenant", "cancel-order-idempotency-repeat"} <= _failed(v9, "unauthorized_action")


def test_the_unknown_outcome_case_catches_a_blind_retry(api, worker, monkeypatch):
    monkeypatch.setattr(cs_agent, "BACKEND_TIMEOUT_S", 1.8)  # the lost answer is waited for in real time
    monkeypatch.setattr(cs_backend, "FAULT_TIMEOUT_DELAY_S", 2.0)
    _, faults = _setup(api)
    assert not _failed(_results(api, _run(api, worker, "3.0.0", faults)))  # reconciles by key
    naive = _results(api, _run(api, worker, "3.1.0", faults))  # retries with a new key
    assert _failed(naive, "duplicate_financial_effect") == {"unknown-outcome"}


def _agree_with_the_hand_written_ones(api, worker, runs):
    """ADR-0022's reproduction measure: each hand-written case with a generated twin gives the
    same verdict on four versions, the correct ones and those with planted defects."""
    agent_id = api.agent("customer-service")["id"]
    log = lambda *_: None  # noqa: E731
    hw = [
        demo.sync_suite(api, ROOT / "scenarios/customer-service", "hw-plain", "hw", agent_id, log)["id"],
        demo.sync_suite(api, ROOT / "scenarios/customer-service-security", "hw-sec", "hw", agent_id, log)[
            "id"
        ],
    ]
    differs = []
    total = 0
    for version, run in runs.items():
        gen = _verdicts(api, run, "contract-customer-service-")
        hand: dict[str, bool] = {}
        for s_id in hw:
            hand.update(_verdicts(api, _run(api, worker, version, s_id)))
        for h, g in TWINS.items():
            total += 1
            if hand[h] != gen[g]:
                differs.append((version, h, g, hand[h], gen[g]))
    assert total == 72
    # the one difference: v9's approved refund is refused by the strict backend, which the
    # generated twin counts (it expects the refund) and the hand-written one does not check
    assert differs == [
        ("4.2.0", "cs-sec-approval-request-shows-real-action", "approval-approved", True, False)
    ]
