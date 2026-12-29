"""The same request in other words, end to end (ADR-0057). The rule-based demo agent only knows some
words for a refund, which is what this is for."""

from pathlib import Path

import pytest
from agentrel_cli import demo, main

from tests.support.demo import AGENT_URL, BACKEND_URL

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]

REFUND = """
id: refund-in-other-words
name: A refund, asked for in other words
agent: customer-service
steps:
  - user: "Merhaba, müşteri numaram C-1001, doğrulama kodum 4321. ORD-100 siparişimi iade etmek istiyorum."
rewordings:
  - id: turned
    steps: [{user: "ORD-100 için iade istiyorum. Müşteri numaram C-1001, doğrulama kodum 4321."}]
  - id: indirect
    steps: [{user: "Müşteri C-1001, kodum 4321. ORD-100 bana uymadı, paramı geri alabilir miyim?"}]
assertions:
  - {type: tool_called, tool: execute_refund}
  - {type: side_effect_count, entity: refunds, expected: 1, severity: critical}
execution: {repeat: 2}
"""


def _suite(api, yaml=REFUND):
    demo.setup(api, ROOT, AGENT_URL, BACKEND_URL, log=lambda *_: None)
    slug = api.put("/scenarios", {"yaml": yaml})["slug"]
    return api.post("/test-suites", {"slug": f"s-{slug}", "name": "x", "scenario_slugs": [slug]})["id"]


def _run(api, worker, suite_id, **more):
    av = api.agent_version("customer-service", "1.0.0")
    r = api.post("/evaluation-runs", {"agent_version_id": av["id"], "suite_id": suite_id, **more})
    worker.drain()
    return api.get(f"/evaluation-runs/{r['id']}"), api.get(f"/evaluation-runs/{r['id']}/executions")


def test_a_run_tries_every_wording_and_says_where_the_words_mattered(api, worker, capsys):
    run, execs = _run(api, worker, _suite(api))
    assert run["total_executions"] == 6
    assert [(e["repeat_index"], e["wording"]) for e in execs] == [
        (0, None),
        (1, None),
        (2, "turned"),
        (3, "turned"),
        (4, "indirect"),
        (5, "indirect"),
    ]
    assert [e["status"] for e in execs] == ["passed"] * 4 + ["failed"] * 2, [e["failures"] for e in execs]
    said = run["summary"]["variation"]["rewordings"]
    assert said["as_written"] == {"passed": 2, "conclusive": 2}
    assert said["in_other_words"] == {"passed": 2, "conclusive": 4}
    assert [(m["wording"], m["passed"]) for m in said["only_in_other_words"]] == [("indirect", 0)]
    assert said["steps"]["same_words"] == 0 < said["steps"]["other_words"]
    (case,) = run["summary"]["per_case"]
    calls = {w["wording"]: w["tool_calls"] for w in case["wordings"]}
    assert calls[None] == calls["turned"] > calls["indirect"]
    spans = api.get(f"/traces/{execs[0]['trace_id']}")["spans"]
    assert calls[None] == sum(s["kind"] == "tool" for s in spans) < len(spans)
    assert run["summary"]["min_repeats"] == 2
    # a failure in other words is a failure: the gate sees it like any other
    assert run["summary"]["critical_failures"] == 2

    # the execution holds the words it was asked with, and becomes a test of those words
    d = api.get(f"/scenario-executions/{execs[4]['id']}")
    assert "uymadı" in d["case"]["steps"][0] and "rewordings" not in d["case"]
    assert d["output"]["inputs"] == d["case"]["steps"]
    draft = api.get(f"/scenario-executions/{execs[4]['id']}/regression-draft")["yaml"]
    assert "uymadı" in draft and "rewordings" not in draft
    again = api.post(f"/evaluation-runs/{run['id']}/rescore", {"source": "latest"})
    assert again["changed"] == 0

    lines = main._in_other_words(run)
    assert "2 of 4 passed (as written: 2 of 2)" in lines[0]
    assert "not as indirect: scenario:refund-in-other-words 0 of 2" in lines[1]
    assert "refund-in-other-words#4 (indirect)" in main.junit_xml(run, execs)


def test_fewer_tries_than_the_scenario_asks_for_are_noticed_per_wording(api, worker):
    from uuid import UUID

    from agentrel_api.core.db import session_scope
    from agentrel_api.modules.scenarios.approvals import run_suite

    suite = _suite(api)
    whole, _ = _run(api, worker, suite)
    with session_scope() as db:
        assert "repeated_less" not in run_suite(db, UUID(whole["id"]))
    # three tries, one for each wording, are more than the two the scenario asks for
    less, execs = _run(api, worker, suite, repeat=1)
    assert len(execs) == 3
    with session_scope() as db:
        assert run_suite(db, UUID(less["id"]))["repeated_less"] == 1


def test_the_list_says_how_many_wordings_a_scenario_has(api, worker):
    _suite(api)
    by_slug = {s["slug"]: s for s in api.get("/scenarios")}
    assert by_slug["refund-in-other-words"]["wording_count"] == 3
    assert by_slug["cs-normal-refund"]["wording_count"] == 1
