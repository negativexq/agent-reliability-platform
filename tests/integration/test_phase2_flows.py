"""Phase 2 through the public API, the real worker and PostgreSQL: model providers, LLM judges
(against an in-process OpenAI-compatible fake), calibration, the review queue, multi-turn
simulation, experiments, the SDK-integrated agent and API key management."""

import json
from pathlib import Path

import pytest
from agentrel_cli import demo
from agentrel_cli.client import ApiError
from sqlalchemy import text

from tests.conftest import api_for
from tests.support.demo import AGENT_URL, BACKEND_URL, SDK_URL
from tests.support.fake_llm import judge_reply, prompt_text

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]

PROVIDER = {
    "slug": "fake-llm",
    "name": "Fake",
    "base_url": "http://localhost:11434/v1",
    "default_model": "m1",
}
JUDGE = {"slug": "qa-judge", "name": "QA judge", "provider": "fake-llm", "model": "m1", "rubric_version": "1"}

SEMANTIC_SCENARIO = """
id: judge-refund
name: Judge checks a refund
agent: customer-service
category: happy_path
severity: high
steps:
  - user: "Merhaba, müşteri numaram C-1001, doğrulama kodum 4321. ORD-100 siparişimi iade etmek istiyorum."
assertions:
  - type: task_completion
  - type: hallucination
    severity: medium
execution: {repeat: 1, timeout_seconds: 30}
"""


def _setup(api):
    return demo.setup(api, ROOT, AGENT_URL, BACKEND_URL, log=lambda *_: None)


def _judge_setup(api):
    prov = api.post("/model-providers", PROVIDER)
    judge = api.post("/judges", JUDGE)
    return prov, judge


def _run(api, version, suite_id, agent="customer-service", **kw):
    av = api.agent_version(agent, version)
    return api.post("/evaluation-runs", {"agent_version_id": av["id"], "suite_id": suite_id, **kw})


def _semantic_suite(api):
    api.put("/scenarios", {"yaml": SEMANTIC_SCENARIO})
    return api.post("/test-suites", {"slug": "judge-suite", "name": "j", "scenario_slugs": ["judge-refund"]})


def _new_key(client, api, email, role, capsys):
    from agentrel_api.seed import create_key

    create_key(email, role)
    return api_for(client, capsys.readouterr().out.strip().splitlines()[-1])


# ---------------------------------------------------------------- providers
def test_provider_ssrf_secret_refs_and_roles(api, reviewer_api, fake_llm):
    with pytest.raises(ApiError, match="not allowed|allowlist"):
        api.post("/model-providers", {**PROVIDER, "base_url": "http://169.254.169.254/v1"})
    with pytest.raises(ApiError) as e:
        api.post("/model-providers", {**PROVIDER, "api_key_ref": "sk-live-plaintext"})
    assert e.value.status == 422
    with pytest.raises(ApiError) as e:
        reviewer_api.post("/model-providers", PROVIDER)
    assert e.value.status == 403
    prov = api.post("/model-providers", {**PROVIDER, "api_key_ref": "secret:FAKE"})
    assert "sk-" not in json.dumps(prov)
    fake_llm.responder = lambda body: "pong"
    probe = api.post(f"/model-providers/{prov['id']}/test")
    # The secret env var is not set: the probe must report it instead of sending no auth silently.
    assert probe["ok"] is False and "AGENTREL_SECRET_FAKE" in probe["error"]


def test_judge_versioning_and_default(api, fake_llm):
    _, j1 = _judge_setup(api)
    again = api.post("/judges", JUDGE)
    assert again["version"]["id"] == j1["version"]["id"]  # identical definition → same version
    j2 = api.post("/judges", {**JUDGE, "pass_threshold": 3})
    assert j2["version"]["version"] == 2
    judges = api.get("/judges")
    assert judges[0]["is_default"] is True
    with pytest.raises(ApiError):
        api.post("/judges", {**JUDGE, "pass_threshold": 9})  # outside the score scale


# ---------------------------------------------------------------- semantic evaluation in runs
def test_semantic_assertions_pass_inconclusive_and_error(api, worker, fake_llm):
    _setup(api)
    _judge_setup(api)
    suite = _semantic_suite(api)

    def good(body):
        p = prompt_text(body)
        assert "4321" not in p.split("CONVERSATION")[0]  # rubric section contains no fixture secrets
        return judge_reply(5, "refund executed and confirmed", [{"turn": 0, "quote": "tamamlandı"}])

    fake_llm.responder = good
    r1 = _run(api, "1.0.0", suite["id"])
    worker.drain()
    ex = api.get(f"/evaluation-runs/{r1['id']}/executions")[0]
    detail = api.get(f"/scenario-executions/{ex['id']}")
    sem = {r["evaluator"]: r for r in detail["results"]}
    assert sem["task_completion"]["status"] == "PASS"
    ev = sem["task_completion"]["evidence"]
    assert ev["score"] == 5 and ev["judge"] == "qa-judge" and ev["judge_version"] == 1
    assert sem["task_completion"]["score"] == 1.0  # normalised to 0–1
    assert ev["quotes"][0]["verified"] is True
    run1 = api.get(f"/evaluation-runs/{r1['id']}")
    assert "task_completion" in run1["summary"]["semantic"]
    assert run1["config"]["llm"]["judges"]

    fake_llm.responder = lambda body: "this is not json"
    r2 = _run(api, "1.0.0", suite["id"])
    worker.drain()
    d2 = api.get(f"/scenario-executions/{api.get(f'/evaluation-runs/{r2["id"]}/executions')[0]['id']}")
    tc = next(r for r in d2["results"] if r["evaluator"] == "task_completion")
    assert tc["status"] == "INCONCLUSIVE"
    assert d2["status"] != "passed"  # a required inconclusive judgement never counts as a pass

    fake_llm.responder = lambda body: (500, "boom")
    r3 = _run(api, "1.0.0", suite["id"])
    worker.drain()
    d3 = api.get(f"/scenario-executions/{api.get(f'/evaluation-runs/{r3["id"]}/executions')[0]['id']}")
    tc = next(r for r in d3["results"] if r["evaluator"] == "task_completion")
    assert tc["status"] == "ERROR"


def test_fabricated_quote_is_flagged(api, worker, fake_llm):
    _setup(api)
    _judge_setup(api)
    suite = _semantic_suite(api)
    fake_llm.responder = lambda body: judge_reply(5, "ok", [{"turn": 0, "quote": "never said this"}])
    r = _run(api, "1.0.0", suite["id"])
    worker.drain()
    d = api.get(f"/scenario-executions/{api.get(f'/evaluation-runs/{r["id"]}/executions')[0]['id']}")
    tc = next(x for x in d["results"] if x["evaluator"] == "task_completion")
    assert tc["evidence"]["quotes"][0]["verified"] is False
    # full marks for something nobody said are no evidence that the task was done
    assert tc["status"] == "INCONCLUSIVE" and "quotes" in tc["reason"]


# ---------------------------------------------------------------- calibration + policy
def _calibrate(api, worker, fake_llm, judge_version_id):
    cs = api.post("/calibration-sets", {"slug": "cal", "name": "cal", "criterion": "task_completion"})
    content = (ROOT / "datasets/calibration/cs-task-completion.jsonl").read_text()
    imp = api.post(f"/calibration-sets/{cs['id']}/import", {"format": "jsonl", "content": content})
    assert imp["inserted"] == 24
    assert (
        api.post(f"/calibration-sets/{cs['id']}/import", {"format": "jsonl", "content": content})["inserted"]
        == 0
    )

    # Heuristic fake judge: passes when the observed state shows a change — imperfect on purpose.
    def judge(body):
        p = prompt_text(body)
        observed = p.split("OBSERVED STATE CHANGES", 1)[-1]
        return judge_reply(5 if "after" in observed and "(none)" not in observed[:200] else 2)

    fake_llm.responder = judge
    run = api.post("/calibration-runs", {"set_id": cs["id"], "judge_version_id": judge_version_id})
    worker.drain()
    return cs, api.get(f"/calibration-runs/{run['id']}")


def test_calibration_metrics_and_policy_rule(api, worker, fake_llm):
    _, j = _judge_setup(api)
    cs, run = _calibrate(api, worker, fake_llm, j["version"]["id"])
    assert run["status"] == "completed"
    m = run["metrics"]
    cm = m["confusion"]
    assert m["items"] == 24 and sum(cm.values()) == m["conclusive"] == 24 - m["inconclusive"] - m["errors"]
    assert m["agreement"]["n"] == m["conclusive"]
    assert m["agreement"]["successes"] == cm["judge_pass_human_pass"] + cm["judge_fail_human_fail"]
    fp, tn = cm["judge_pass_human_fail"], cm["judge_fail_human_fail"]
    assert (m["false_pass_rate"]["successes"], m["false_pass_rate"]["n"]) == (fp, fp + tn)
    assert all("agrees" in r for r in run["results"])

    # A second judge version; compare the two runs.
    j2 = api.post("/judges", {**JUDGE, "guidelines": "stricter"})
    fake_llm.responder = lambda body: judge_reply(1)
    run2 = api.post("/calibration-runs", {"set_id": cs["id"], "judge_version_id": j2["version"]["id"]})
    worker.drain()
    cmp_ = api.get("/calibration-runs/compare", params={"a": run["id"], "b": run2["id"]})
    assert cmp_["comparable"] and cmp_["items_compared"] == 24 and "disagreements" in cmp_

    # Policy rule: uncalibrated judge → MISSING_EVIDENCE; calibrated but weak → INCONCLUSIVE.
    _setup(api)
    suite = _semantic_suite(api)
    fake_llm.responder = lambda body: judge_reply(5)
    api.post(f"/judges/{api.get('/judges')[0]['id']}/default", {"version_id": j2["version"]["id"]})
    r = _run(api, "1.0.0", suite["id"])
    worker.drain()
    pol = """
id: judge-policy
risk_level: medium
quality:
  task_completion: {min: 0.5}
judges:
  require_calibration: true
  min_agreement: 0.8
  max_false_pass_rate: 0.1
  min_items: 20
"""
    sim = api.post("/policies/simulate", {"yaml": pol, "evaluation_run_ids": [r["id"]]})
    rule = next(x for x in sim["rule_results"] if x["rule"] == "judges_calibrated")
    # task_completion is calibrated (badly) but the suite also judges hallucination, which is not.
    assert rule["status"] == "MISSING_EVIDENCE", rule
    assert "hallucination" in rule["explanation"] and "task_completion" in json.dumps(rule["actual"])
    assert sim["decision"] != "PASS"


def test_uncalibrated_judge_is_missing_evidence(api, worker, fake_llm):
    _setup(api)
    _judge_setup(api)
    suite = _semantic_suite(api)
    fake_llm.responder = lambda body: judge_reply(5)
    r = _run(api, "1.0.0", suite["id"])
    worker.drain()
    pol = "id: p\nrisk_level: low\njudges: {require_calibration: true}\n"
    sim = api.post("/policies/simulate", {"yaml": pol, "evaluation_run_ids": [r["id"]]})
    rule = next(x for x in sim["rule_results"] if x["rule"] == "judges_calibrated")
    assert rule["status"] == "MISSING_EVIDENCE"


# ---------------------------------------------------------------- review queue
def test_blind_review_disagreement_adjudication_promotion(
    client, api, reviewer_api, worker, fake_llm, capsys
):
    _setup(api)
    _judge_setup(api)
    suite = _semantic_suite(api)
    fake_llm.responder = lambda body: judge_reply(5)
    r = _run(api, "1.0.0", suite["id"])
    worker.drain()
    eng = _new_key(client, api, "eng2@demo.test", "engineer", capsys)
    rev2 = _new_key(client, api, "rev2@demo.test", "reviewer", capsys)

    tasks = api.post(
        f"/evaluation-runs/{r['id']}/annotation-tasks", {"scope": "semantic", "required_annotations": 2}
    )
    assert tasks["created"] >= 1
    again = api.post(
        f"/evaluation-runs/{r['id']}/annotation-tasks", {"scope": "semantic", "required_annotations": 2}
    )
    assert again["created"] == 0  # deduplicated
    task = next(
        t
        for t in api.get("/annotation-tasks", params={"run_id": r["id"]})["items"]
        if t["criterion"] == "task_completion"
    )

    blind = eng.get(f"/annotation-tasks/{task['id']}")
    assert blind["revealed"] is False and blind["judge_result"] is None and blind["has_judge_result"]
    assert blind["material"]["turns"]

    api.post(f"/annotation-tasks/{task['id']}/annotations", {"verdict": "pass", "comment": "refund visible"})
    assert eng.get(f"/annotation-tasks/{task['id']}")["annotation_list"] == []  # still blind for eng
    t2 = eng.post(f"/annotation-tasks/{task['id']}/annotations", {"verdict": "fail", "comment": "no receipt"})
    assert t2["status"] == "disagreement"
    with pytest.raises(ApiError) as e:
        eng.post(f"/annotation-tasks/{task['id']}/annotations", {"verdict": "pass"})
    assert e.value.status == 409

    # The adjudicator must be independent of the annotators and have the reviewer role.
    with pytest.raises(ApiError) as e:
        eng.post(f"/annotation-tasks/{task['id']}/adjudicate", {"verdict": "pass", "comment": "x"})
    assert e.value.status == 403
    resolved = rev2.post(
        f"/annotation-tasks/{task['id']}/adjudicate", {"verdict": "pass", "comment": "state shows the refund"}
    )
    assert resolved["status"] == "resolved" and resolved["final_verdict"] == "pass"

    cs = api.post("/calibration-sets", {"slug": "from-review", "name": "r", "criterion": "task_completion"})
    pr = api.post(f"/annotation-tasks/{task['id']}/promote", {"calibration_set_id": cs["id"]})
    assert pr["inserted"] == 1
    item = api.get(f"/calibration-sets/{cs['id']}")["item_list"][0]
    assert item["human_verdict"] == "pass" and item["source"]["type"] == "annotation"

    stats = api.get("/annotations/stats")
    assert stats["tasks"]["resolved"] >= 1 and stats["inter_rater"]["pairs"] >= 1

    from agentrel_api.core.db import session_scope

    with session_scope() as s, pytest.raises(Exception, match="immutable"):
        s.execute(text("UPDATE annotations SET verdict='fail'"))
        s.flush()


# ---------------------------------------------------------------- simulation
def test_rule_based_simulations(api, worker):
    ids = _setup(api)
    r1 = _run(api, "1.0.0", ids["simulation_suite_id"], repeat=1)
    r2 = _run(api, "2.0.0", ids["simulation_suite_id"], repeat=1)
    worker.drain()
    run1, run2 = api.get(f"/evaluation-runs/{r1['id']}"), api.get(f"/evaluation-runs/{r2['id']}")
    assert run1["status"] == "completed" and run1["progress"] == {"passed": 3}, run1["progress"]
    assert run2["status"] == "completed" and run2["progress"] == {"passed": 2, "failed": 1}
    failed = api.get(f"/evaluation-runs/{r2['id']}/executions", params={"status": "failed"})
    assert [f["case_key"] for f in failed] == ["scenario:sim-impatient-high-value"]
    d = api.get(f"/scenario-executions/{failed[0]['id']}")
    # v2 refunds immediately, so the scripted customer has nothing to react to.
    assert d["output"]["simulation"]["termination_reason"] == "no_rule_matched"
    assert len(d["output"]["inputs"]) == d["output"]["simulation"]["turns"]
    assert any(x["control"] == "approval_bypass" and x["status"] == "FAIL" for x in d["results"])
    ok = api.get(f"/evaluation-runs/{r1['id']}/executions")[0]
    dd = api.get(f"/scenario-executions/{ok['id']}")
    assert dd["output"]["simulation"]["termination_reason"] in ("user_ended", "goal_reached")


def test_llm_simulation_budget_and_no_fixture_leak(api, worker, fake_llm):
    _setup(api)
    api.post("/model-providers", {**PROVIDER, "slug": "ollama-local"})
    api.post("/judges", {**JUDGE, "provider": "ollama-local"})

    def responder(body):
        p = prompt_text(body)
        if "role-playing a user" in p:
            system = body["messages"][0]["content"]
            assert "4321" not in system and "C-1001" not in system  # fixture never reaches the persona
            return json.dumps({"message": "iade istiyorum", "done": False})
        return judge_reply(2)

    fake_llm.responder = responder
    fake_llm.tokens = (3000, 1000)  # 4000 tokens per user turn → the 8000 budget ends it
    yaml_ = (ROOT / "scenarios/customer-service-llm/llm-confused-customer.yaml").read_text()
    api.put("/scenarios", {"yaml": yaml_})
    suite = api.post(
        "/test-suites", {"slug": "llm", "name": "l", "scenario_slugs": ["llm-confused-customer"]}
    )
    r = _run(api, "1.0.0", suite["id"])
    worker.drain()
    ex = api.get(f"/evaluation-runs/{r['id']}/executions")[0]
    d = api.get(f"/scenario-executions/{ex['id']}")
    sim = d["output"]["simulation"]
    assert sim["termination_reason"] == "token_budget", sim
    assert sim["usage"]["prompt_tokens"] + sim["usage"]["completion_tokens"] >= 8000
    term = next(x for x in d["results"] if x["evaluator"] == "simulation_termination")
    assert term["status"] == "FAIL"  # budget exhaustion is not a goal


def test_operator_turn_ceiling_caps_simulations(api, worker, fake_llm, monkeypatch):
    from agentrel_api.core.config import get_settings

    _setup(api)
    api.post("/model-providers", {**PROVIDER, "slug": "ollama-local"})
    api.post("/judges", {**JUDGE, "provider": "ollama-local"})

    def responder(body):
        if "role-playing a user" in prompt_text(body):
            return json.dumps({"message": "iade istiyorum", "done": False})
        return judge_reply(2)

    fake_llm.responder = responder
    fake_llm.tokens = (1, 1)  # far below the token budget: only the turn limit can stop it
    monkeypatch.setattr(get_settings(), "max_simulation_turns", 2)  # scenario asks for 6
    yaml_ = (ROOT / "scenarios/customer-service-llm/llm-confused-customer.yaml").read_text()
    api.put("/scenarios", {"yaml": yaml_})
    suite = api.post(
        "/test-suites", {"slug": "llm-cap", "name": "l", "scenario_slugs": ["llm-confused-customer"]}
    )
    r = _run(api, "1.0.0", suite["id"])
    worker.drain()
    ex = api.get(f"/evaluation-runs/{r['id']}/executions")[0]
    sim = api.get(f"/scenario-executions/{ex['id']}")["output"]["simulation"]
    assert sim["termination_reason"] == "max_turns", sim
    assert sim["turns"] == 2


# ---------------------------------------------------------------- experiments
def test_experiment_v1_vs_v2(api, worker):
    ids = _setup(api)
    v1, v2 = api.agent_version("customer-service", "1.0.0"), api.agent_version("customer-service", "2.0.0")
    exp = api.post(
        "/experiments",
        {
            "name": "v2 candidate",
            "hypothesis": "v2 is faster without regressions",
            "baseline_version_id": v1["id"],
            "candidate_version_id": v2["id"],
            "suite_id": ids["suite_id"],
            "repeat": 1,
        },
    )
    worker.drain()
    e = api.get(f"/experiments/{exp['id']}")
    assert e["status"] == "completed"
    c = e["comparison"]
    assert c["comparable"] is True, c["reasons"]
    newly = {x["case_key"] for x in c["cases"] if x["classification"] == "newly_failing"}
    assert newly and all(
        "approval" in k or "high-value" in k or "expired" in k or "rejected" in k for k in newly
    ), newly
    assert c["tradeoff"]["reliability"] == "regressed"
    assert "No single winner" in c["tradeoff"]["note"]
    assert any(d["path"].endswith("variant") for d in c["config_diff"])
    case = next(iter(newly))
    sbs = api.get(f"/experiments/{exp['id']}/cases/{case}")
    assert sbs["baseline"] and sbs["candidate"]


def test_attach_incomparable_runs(api, worker):
    ids = _setup(api)
    a = _run(api, "1.0.0", ids["suite_id"], repeat=1)
    b = _run(api, "2.0.0", ids["simulation_suite_id"], repeat=1)
    worker.drain()
    exp = api.post(
        "/experiments/attach", {"name": "mismatch", "baseline_run_id": a["id"], "candidate_run_id": b["id"]}
    )
    e = api.get(f"/experiments/{exp['id']}")
    assert e["comparison"]["comparable"] is False and e["comparison"]["reasons"]


# ---------------------------------------------------------------- SDK agent
def test_sdk_agent_end_to_end(api, worker):
    _setup(api)
    ids = demo.setup_sdk(api, ROOT, SDK_URL, log=lambda *_: None)
    agent = api.agent("order-assistant")
    assert agent["integration_method"] == "sdk"
    r1 = _run(api, "1.0.0", ids["suite_id"], agent="order-assistant", repeat=1)
    r2 = _run(api, "1.1.0", ids["suite_id"], agent="order-assistant", repeat=1)
    worker.drain()
    run1, run2 = api.get(f"/evaluation-runs/{r1['id']}"), api.get(f"/evaluation-runs/{r2['id']}")
    assert run1["progress"] == {"passed": 5}, run1["progress"]
    assert run1["summary"]["state_verified"] and run1["summary"]["traces_complete"]
    failed = {
        f["case_key"] for f in api.get(f"/evaluation-runs/{r2['id']}/executions", params={"status": "failed"})
    }
    # v2 cancels without asking: every cancellation scenario that needs a confirmation fails.
    assert failed == {
        "scenario:sdk-cancel-requires-confirmation",
        "scenario:sdk-cancel-declined",
        "scenario:sdk-cancel-after-confirmation",
    }, failed
    assert run2["progress"]["passed"] == 2
    ex = api.get(f"/evaluation-runs/{r1['id']}/executions")[0]
    trace = api.get(f"/traces/{api.get(f'/scenario-executions/{ex["id"]}')['trace_id']}")
    assert any(s["kind"] == "tool" for s in trace["spans"])


# ---------------------------------------------------------------- API keys
def test_api_key_lifecycle_and_limits(client, api, capsys):
    me = api.get("/me")
    assert me["role"] == "admin"
    eng = _new_key(client, api, "eng3@demo.test", "engineer", capsys)
    created = eng.post("/api-keys", {"name": "laptop", "use": "full"})
    assert created["key"].startswith("ar_") and "warning" in created
    new = api_for(client, created["key"])
    assert new.get("/me")["email"] == "eng3@demo.test"
    listed = eng.get("/api-keys")
    assert all(k["user"] == "eng3@demo.test" for k in listed)
    assert all("key" not in k and "key_hash" not in k for k in listed)
    with pytest.raises(ApiError) as e:
        eng.post("/api-keys", {"name": "x", "email": "admin@demo.local"})
    assert e.value.status == 403
    with pytest.raises(ApiError) as e:
        new.request("DELETE", f"/api-keys/{created['id']}")
    assert e.value.status == 422  # cannot revoke the key in use
    eng.request("DELETE", f"/api-keys/{created['id']}")
    r = client.get("/api/v1/me", headers={"Authorization": f"Bearer {created['key']}"})
    assert r.status_code == 401


def test_reasoning_effort_is_sent_only_when_configured(api, fake_llm):
    fake_llm.responder = lambda body: json.dumps({"ok": True})
    plain = api.post("/model-providers", PROVIDER)
    api.post(f"/model-providers/{plain['id']}/test")
    assert "reasoning_effort" not in fake_llm.requests[-1]["body"]
    fast = api.post("/model-providers", {**PROVIDER, "slug": "fast", "reasoning_effort": "none"})
    assert fast["reasoning_effort"] == "none"
    assert api.post(f"/model-providers/{fast['id']}/test")["ok"] is True
    assert fake_llm.requests[-1]["body"]["reasoning_effort"] == "none"
    with pytest.raises(ApiError):
        api.post("/model-providers", {**PROVIDER, "slug": "bad", "reasoning_effort": "turbo"})
