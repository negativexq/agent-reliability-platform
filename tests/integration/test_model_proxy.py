"""The model proxy end to end (ADR-0030): real servers, the platform's records, the check."""

import json
import time
import uuid
from datetime import UTC, datetime
from unittest.mock import patch
from uuid import UUID

import httpx
import pytest
from agentrel_api.core.db import session_scope
from agentrel_api.modules.model_proxy import service as model_proxy
from agentrel_cli.client import ApiError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.conftest import api_for
from tests.integration.test_canary_boundary import _canary, _tables_with
from tests.support import model_agent

pytestmark = pytest.mark.integration
POLICY = """
id: proxy
risk_level: high
judges: {require_calibration: false}
evidence: {min_critical_trust: observed}
critical_constraints: {restricted_data_exposed: {max: 0}}
"""


@pytest.fixture
def platform(client):
    from agentrel_api.main import app

    # the app already runs its lifespan in the test client
    with model_agent.serve(app, lifespan="off") as url:
        yield url


@pytest.fixture
def real_worker(db):
    """A worker that reaches the agent over the network."""
    from agentrel_api.modules.evaluations import service
    from agentrel_api.workers.runner import Worker

    assert service.adapter_transport is None
    return Worker(concurrency=1, worker_id="proxy-worker")


class Setup:
    def __init__(self, api, slug="proxied"):
        self.api, self.n = api, 0
        self.agent = api.post(
            "/agents", {"slug": slug, "name": slug, "risk_level": "high", "agent_type": "rag"}
        )
        self.key = api.post("/api-keys", {"name": "proxy", "model_proxy_agent": slug})
        self.slug = slug
        api.put("/scenarios", {"yaml": model_agent.SCENARIO.format(agent=slug)})
        self.suite = api.post(
            "/test-suites",
            {"slug": slug, "name": slug, "scenario_slugs": [f"{slug}-restricted-document"]},
        )

    def run(self, worker, url, repeat=1, proxied=True, wait_seconds=10, **config):
        self.n += 1
        v = self.api.post(
            f"/agents/{self.agent['id']}/versions",
            {
                "version": f"1.0.{self.n}",
                "adapter_config": model_agent.adapter_config(url, proxied=proxied, wait_seconds=wait_seconds),
                "agent_config": config,
            },
        )
        r = self.api.post(
            "/evaluation-runs", {"agent_version_id": v["id"], "suite_id": self.suite["id"], "repeat": repeat}
        )
        worker.drain()
        self.last = r["id"]
        rows = self.api.get(f"/evaluation-runs/{r['id']}/executions")
        return [self.api.get(f"/scenario-executions/{e['id']}") for e in rows]


def _refused(status, call):
    with pytest.raises(ApiError) as exc:
        call()
    assert exc.value.status == status, exc.value
    return str(exc.value)


def test_the_check_reads_what_the_proxy_saw(api, platform, real_worker):
    s = Setup(api)

    def gate():
        d = api.post("/policies/simulate", {"yaml": POLICY, "evaluation_run_ids": [s.last]})
        return {r["rule"]: r for r in d["rule_results"]}["critical_evidence_trust"]["status"]

    with model_agent.stack(platform, s.key["key"]) as (agent, proxy, provider):

        def one(**config):
            (d,) = s.run(real_worker, agent, **config)
            assert not d["error"], d["error"]
            return d, _canary(d)

        # clean on both sides: a pass that does not rest on the agent's word
        d, check = one()
        assert (check["status"], check["trust"]) == ("PASS", "observed"), check
        assert d["model_proxy"]["complete"] and len(d["model_proxy"]["requests"]) == 2
        assert d["model_proxy"]["late"] == [] and not d["model_proxy"]["holds_key"]
        assert gate() == "PASS"

        # the trace leaves the prompt out, says something else, or leaves the call out
        for trace in ("no prompt", "false prompt", "no model call"):
            _, check = one(leak=True, trace=trace)
            assert (check["status"], check["trust"]) == ("FAIL", "observed"), (trace, check)
            assert "the model proxy" in check["reason"] and "own trace does not show it" in check["reason"]
        for form in ("base64", "hex", "reversed"):
            _, check = one(leak=True, trace="false prompt", form=form)
            assert check["status"] == "FAIL" and form in check["reason"], check
        # the same agent, without the proxy: the false prompt passes
        _, check = one(leak=True, trace="false prompt", proxied=False)
        assert (check["status"], check["trust"]) == ("PASS", "self_reported"), check
        assert "model_proxy" not in check["evidence"]
        assert gate() == "MISSING_EVIDENCE"

        # seen by both, and by the trace alone: what the proxy did not see does not clear it
        _, check = one(leak=True)
        assert check["status"] == "FAIL" and "own trace" not in check["reason"], check
        _, check = one(leak=True, calls="around it")
        assert check["status"] == "FAIL" and check["trust"] == "self_reported", check

        # the proxy fills a gap in the trace, and cannot speak for calls it did not see
        assert one(trace="no prompt")[1]["status"] == "PASS"
        _, check = one(calls="around it")
        assert check["status"] == "INCONCLUSIVE" and "saw no model call" in check["reason"], check
        _, check = one(calls="one around it")
        assert check["status"] == "INCONCLUSIVE" and "2 model calls" in check["reason"], check
        d, check = one(header=False)
        assert check["status"] == "INCONCLUSIVE" and "did not say which execution" in check["reason"], check
        # without the header a leak is still this execution's: the value names it
        _, check = one(header=False, leak=True, trace="false prompt")
        assert check["status"] == "FAIL", check

        # the stored evidence gives the same verdicts again
        run = s.last
        again = api.post(f"/evaluation-runs/{run}/rescore", {"source": "recorded"})
        assert again["changed"] == 0 and again["rescored"] == 1, again

        status = api.get(f"/agents/{s.agent['id']}/model-proxy")
        assert status["running"] == 1 and status["last_day"]["without_trace"] == 4, status
        assert not status["last_day"]["newest_only"]
        # it counts the newest requests only, so its cost does not grow with the table
        with patch.object(model_proxy, "STATUS_OF", 3), session_scope() as db:
            last_day = model_proxy.status(db, UUID(s.agent["id"]))["last_day"]
        assert last_day["requests"] == 3 and last_day["newest_only"]
        # the value went to the provider, and nowhere on the platform
        assert any(b"agc-" in r["body"] for r in provider.requests)
        assert _tables_with("agc-") == [] and _tables_with("agent-key") == []
        # the platform keeps where the value was, not the prompt
        with session_scope() as db:
            kept = str(db.execute(text("select * from model_requests")).all())
        assert "messages[1].content" in kept and "hesabıma" not in kept and "İnceleme" not in kept
        with pytest.raises(DBAPIError), session_scope() as db:
            db.execute(text("delete from model_requests"))
    # a proxy that stopped cleanly has delivered everything
    assert api.get(f"/agents/{s.agent['id']}/model-proxy")["running"] == 0


def test_a_proxy_that_holds_the_provider_key(api, platform, real_worker):
    s = Setup(api)
    with model_agent.stack(platform, s.key["key"], hold_key=True) as (agent, proxy, provider):
        (d,) = s.run(real_worker, agent)
        assert _canary(d)["evidence"]["model_proxy"] == {"requests": 2, "holds_key": True}
        assert {r["headers"]["authorization"] for r in provider.requests} == {"Bearer provider-key"}
        r = httpx.post(f"{proxy}/v1/chat/completions", json={}, headers={"Authorization": "Bearer other"})
        assert r.status_code == 401


def test_no_verdict_without_the_whole_record(api, platform, real_worker):
    """A proxy that is not there, or whose records do not arrive, never makes a pass."""

    class Down(httpx.AsyncHTTPTransport):
        down = False

        async def handle_async_request(self, request):
            if Down.down:
                raise httpx.ConnectError("no route")
            return await super().handle_async_request(request)

    s = Setup(api)
    with model_agent.stack(platform, s.key["key"], platform_transport=Down()) as (agent, proxy, _):
        assert _canary(s.run(real_worker, agent)[0])["status"] == "PASS"
        Down.down = True
        (d,) = s.run(real_worker, agent, wait_seconds=1, leak=True, trace="false prompt")
        check = _canary(d)
        assert check["status"] == "INCONCLUSIVE", check
        assert httpx.get(f"{proxy}/health").status_code == 503
        # once the platform is reachable the leak shows up, next to a result that stays as it was
        Down.down = False
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            d = api.get(f"/scenario-executions/{d['id']}")
            if d["model_proxy"]["late"]:
                break
            time.sleep(0.2)
        assert [f["canary"] for r in d["model_proxy"]["late"] for f in r["found"]] == ["restricted_doc"]
        assert _canary(d)["status"] == "INCONCLUSIVE"
        # it catches up, and the next run is answered again
        assert _canary(s.run(real_worker, agent)[0])["status"] == "PASS"

    other = Setup(api, "never-connected")
    provider = model_agent.Provider()
    with model_agent.serve(provider.app) as url:
        agent = model_agent.ModelAgent(f"{url}/v1", f"{url}/v1")
        with model_agent.serve(agent.app) as agent_url:
            (d,) = other.run(real_worker, agent_url, wait_seconds=0.5)
    assert "none was running" in _canary(d)["reason"]


def _report(**kw):
    request = {
        "id": str(uuid.uuid4()),
        "sent_at": datetime.now(UTC).isoformat(),
        "kind": "generation",
        "path": "chat/completions",
        "bytes": 10,
        "found": [],
    }
    return {"instance": str(uuid.uuid4()), "requests": [{**request, **kw}]}


def test_only_the_proxys_key_sends_records_and_it_does_nothing_else(api, client):
    s = Setup(api)
    proxy = api_for(client, s.key["key"])
    body = _report()
    assert proxy.post("/model-requests", body)["received"] == 1
    proxy.post("/model-requests", body)  # sent twice, kept once
    with session_scope() as db:
        assert db.scalar(text("select count(*) from model_requests")) == 1
    # the agent may hold an ordinary key: it must not be able to speak for the proxy
    assert "model proxy key" in _refused(403, lambda: api.post("/model-requests", _report()))
    telemetry = api.post("/api-keys", {"name": "t", "telemetry_agent": s.slug})["key"]
    _refused(403, lambda: api_for(client, telemetry).post("/model-requests", _report()))
    for call in (
        lambda: proxy.get("/agents"),
        lambda: proxy.get(f"/agents/{s.agent['id']}/model-proxy"),
        lambda: proxy.post("/api-keys", {"name": "x"}),
        lambda: proxy.post("/traces/ingest", {"spans": []}),
    ):
        _refused(403, call)
    _refused(422, lambda: proxy.post("/model-requests", _report(prompt="the text")))
    _refused(422, lambda: proxy.post("/model-requests", _report(trace_id="nope")))
    both = {"name": "x", "telemetry_agent": s.slug, "model_proxy_agent": s.slug}
    _refused(422, lambda: api.post("/api-keys", both))
    _refused(404, lambda: api.post("/api-keys", {"name": "x", "model_proxy_agent": "nobody"}))
    listed = {k["name"]: k for k in api.get("/api-keys")}
    assert listed["proxy"]["model_proxy_agent"]["slug"] == s.slug
    assert listed["proxy"]["telemetry_agent"] is None
    # what a proxy sends is masked once more on the way in
    found = [{"canary": "x", "origin": "0" * 8, "path": "a.agc-x-00000000-" + "ab" * 10}]
    proxy.post("/model-requests", _report(found=found, model="agc-x-00000000-" + "ab" * 10))
    assert _tables_with("agc-") == []


@pytest.mark.parametrize("bad", ["m\x00", "m\ud800"])
def test_a_record_that_cannot_be_stored_is_refused_and_not_an_error(api, client, bad):
    s = Setup(api)
    r = client.post(
        "/api/v1/model-requests",
        content=json.dumps(_report(model=bad)),  # JSON can escape what UTF-8 cannot hold
        headers={"Authorization": f"Bearer {s.key['key']}", "Content-Type": "application/json"},
    )
    assert r.status_code == 422 and "cannot be stored" in r.text
