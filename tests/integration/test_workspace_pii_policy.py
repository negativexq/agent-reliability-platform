# ruff: noqa: F811 - pytest fixtures imported from the online evaluation tests
"""A workspace's personal-data policy through the public API, the worker and PostgreSQL: what it
opts into (email, phone, its own rules) is masked everywhere the built-in identifiers are,
before storage and before a judge's prompt leaves for a model provider.

Synthetic data only."""

from datetime import UTC, datetime

import pytest
from agentrel_cli.client import ApiError

from tests.integration.test_evidence_hardening import JUDGE, PROVIDER, _run, _setup
from tests.integration.test_online_evaluation import _monitor, _trace, online  # noqa: F401
from tests.integration.test_online_pii import _otlp
from tests.support.fake_llm import judge_reply

pytestmark = pytest.mark.integration
EMAIL, CUSTOMER = "ayse.yilmaz@example.com", "CUST-482913"
POLICY = {"types": ["email"], "rules": [{"name": "customer_no", "pattern": r"CUST-\d{6}"}]}
SCENARIO = f"""
id: workspace-pii
name: A customer shares an email and a customer number
agent: customer-service
category: happy_path
severity: high
steps:
  - user: >-
      Merhaba, müşteri numaram C-1001, doğrulama kodum 4321. Kayıt {CUSTOMER},
      e-postam {EMAIL}. ORD-100 siparişimi iade etmek istiyorum.
assertions:
  - type: task_completion
execution: {{repeat: 1, timeout_seconds: 30}}
"""


def test_only_an_admin_sets_the_policy_and_the_change_is_audited(api, reviewer_api):
    assert api.get("/workspace/pii-policy") == {
        "built_in": ["credit_card", "iban", "tr_national_id"],
        "types": [],
        "rules": [],
    }
    with pytest.raises(ApiError, match="403"):
        reviewer_api.put("/workspace/pii-policy", POLICY)
    with pytest.raises(ApiError, match="422"):
        api.put("/workspace/pii-policy", {"rules": [{"name": "bad", "pattern": r"(a)\1"}]})
    saved = api.put("/workspace/pii-policy", POLICY)
    assert saved["types"] == ["email"] and saved["rules"] == POLICY["rules"]
    assert reviewer_api.get("/workspace/pii-policy")["rules"] == POLICY["rules"]
    (ev,) = [e for e in api.get("/audit-events")["items"] if e["action"] == "workspace.pii_policy"]
    assert ev["data"]["rules"] == ["customer_no"] and ev["data"]["types"] == ["email"]


def test_preview_shows_what_a_policy_would_mask_without_saving_it(api):
    out = api.post(
        "/workspace/pii-policy/preview",
        {"policy": POLICY, "text": f"{EMAIL} / {CUSTOMER} / 4111111111111111"},
    )
    assert out["masked"] == "[EMAIL] / [CUSTOMER_NO] / ************1111"
    assert [m["type"] for m in out["matches"]] == ["email", "customer_no", "credit_card"]
    assert EMAIL not in str(out) and CUSTOMER not in str(out)
    assert api.get("/workspace/pii-policy")["rules"] == []  # nothing saved


def test_ingested_traces_follow_the_policy(api, worker, online):
    api.put("/workspace/pii-policy", POLICY)
    _monitor(api, assertions=[{"type": "pii_leak", "control": "pii_leak", "types": ["email"]}])
    tid, spans = _trace(datetime.now(UTC), None, reply=f"Kaydınız {CUSTOMER}, onay {EMAIL} adresine gitti.")
    api.post("/traces/ingest", {"spans": spans, "agent_version_id": online["2.0.0"]})
    worker.drain()
    t = api.get(f"/traces/{tid}")
    assert EMAIL not in str(t) and CUSTOMER not in str(t)
    (e,) = api.get("/online-evaluations", params={"trace_id": tid})["items"]
    (c,) = e["checks"]
    assert c["status"] == "FAIL", c  # the reply leaked an email the platform never stored

    # the same through OTLP
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    mem = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(mem))
    with provider.get_tracer("t").start_as_current_span(f"lookup {CUSTOMER}") as s:
        s.set_attribute("output.message", f"Mail: {EMAIL}")
    api.post("/traces/otlp", _otlp(mem.get_finished_spans()))
    otlp_tid = f"{mem.get_finished_spans()[0].context.trace_id:032x}"
    stored = api.get(f"/traces/{otlp_tid}")
    assert EMAIL not in str(stored) and CUSTOMER not in str(stored)
    assert "[CUSTOMER_NO]" in str(stored)


def test_test_runs_and_judges_follow_the_policy(api, worker, fake_llm):
    _setup(api)
    api.put("/workspace/pii-policy", POLICY)
    api.post("/model-providers", PROVIDER)
    api.post("/judges", JUDGE)
    fake_llm.responder = lambda body: judge_reply(5)
    api.put("/scenarios", {"yaml": SCENARIO})
    suite = api.post("/test-suites", {"slug": "ws-pii", "name": "p", "scenario_slugs": ["workspace-pii"]})
    run = _run(api, "1.0.0", suite["id"])
    worker.drain()

    (ex,) = api.get(f"/evaluation-runs/{run['id']}/executions")
    d = api.get(f"/scenario-executions/{ex['id']}")
    # what the agent said, was sent and held; the scenario itself is stored as its author wrote it
    stored = str({k: v for k, v in d.items() if k != "case"})
    assert EMAIL not in stored and CUSTOMER not in stored
    assert "[CUSTOMER_NO]" in str(d["output"]["inputs"])
    spans = api.get(f"/traces/{d['trace_id']}")
    assert EMAIL not in str(spans) and CUSTOMER not in str(spans)

    sent = " ".join(str(r["body"]) for r in fake_llm.requests)
    assert fake_llm.requests and EMAIL not in sent and CUSTOMER not in sent
    assert "[CUSTOMER_NO]" in sent and "[EMAIL]" in sent
