"""Phase 6: alert delivery (ADR-0019): channels, rules and the delivery outbox.

Receivers are in-process (an HTTP endpoint and an SMTP sink); all data is synthetic.
"""

import contextlib
import hashlib
import hmac
from datetime import UTC, datetime, timedelta

import pytest
from agentrel_cli.client import ApiError
from sqlalchemy import text

from tests.integration.test_online_evaluation import _ingest, _monitor, online  # noqa: F401
from tests.support.receivers import HttpReceiver, SmtpSink

pytestmark = pytest.mark.integration
SIGNING_KEY = "test-signing-key-0000"


@pytest.fixture
def secrets_env(monkeypatch):
    monkeypatch.setenv("AGENTREL_SECRET_ALERT_HOOK", SIGNING_KEY)


@pytest.fixture
def receiver():
    with HttpReceiver() as r:
        yield r


def _jobs_due():
    """Skips the queue's retry backoff. A minute back, because `claim` compares with the
    worker's clock and the database's may run a little ahead of it."""
    from agentrel_api.core.db import get_engine

    with get_engine().begin() as c:
        c.execute(text("UPDATE jobs SET run_after = now() - interval '1 minute' WHERE status = 'queued'"))


def _webhook(api, receiver, slug="ops-hook", **cfg):
    return api.post(
        "/alert-channels",
        {
            "slug": slug,
            "name": "Ops webhook",
            "kind": "webhook",
            "config": {"url": receiver.url(f"/{slug}"), "signing_secret_ref": "secret:ALERT_HOOK", **cfg},
        },
    )


def _verify(req) -> None:
    ts = req.headers["X-AgentRel-Timestamp"]
    want = hmac.new(SIGNING_KEY.encode(), ts.encode() + b"." + req.body, hashlib.sha256).hexdigest()
    assert req.headers["X-AgentRel-Signature"] == f"sha256={want}"


def test_channels_and_rules_are_admin_only_and_validated(api, reviewer_api, receiver):
    ch = _webhook(api, receiver)
    assert ch["destination"] == receiver.url("/ops-hook") and ch["config"]["signing_secret_ref"]
    assert [c["slug"] for c in reviewer_api.get("/alert-channels")["items"]] == ["ops-hook"]

    def bad(body):
        with pytest.raises(ApiError) as e:
            api.post("/alert-channels", {"slug": "bad", "name": "Bad", **body})
        return e.value.status, str(e.value)

    assert bad({"kind": "webhook", "config": {"url": "https://example.com/x"}})[0] == 422
    status, msg = bad({"kind": "webhook", "config": {"url": "https://example.com/x"}})
    assert "AGENTREL_ALLOWED_ALERT_HOSTS" in msg
    status, msg = bad({"kind": "webhook", "config": {"url": receiver.url(), "signing_secret_ref": "hunter2"}})
    assert status == 422 and "secret reference" in msg
    assert bad({"kind": "webhook", "config": {"url": receiver.url(), "token": "x"}})[0] == 422
    assert bad({"kind": "slack", "config": {"url_ref": "https://hooks.slack.com/services/x"}})[0] == 422
    assert bad({"kind": "email", "config": {"to": "not-an-address"}})[0] == 422
    assert bad({"kind": "pager", "config": {}})[0] == 422
    with pytest.raises(ApiError) as e:
        _webhook(api, receiver)
    assert e.value.status == 409

    email = api.post(
        "/alert-channels",
        {
            "slug": "oncall-mail",
            "name": "On-call",
            "kind": "email",
            "config": {"to": "a@x.io, b@x.io a@x.io"},
        },
    )
    assert email["config"] == {"to": ["a@x.io", "b@x.io"]}

    with pytest.raises(ApiError) as e:
        reviewer_api.post(
            "/alert-channels", {"slug": "r", "name": "R", "kind": "email", "config": {"to": "r@x.io"}}
        )
    assert e.value.status == 403

    rule = {"slug": "critical", "name": "Critical", "channel_id": ch["id"], "events": ["finding.opened"]}
    with pytest.raises(ApiError) as e:
        api.post("/alert-rules", {**rule, "events": ["finding.exploded"]})
    assert e.value.status == 422
    with pytest.raises(ApiError) as e:
        api.post("/alert-rules", {**rule, "agent_ids": ["00000000-0000-0000-0000-000000000000"]})
    assert e.value.status in (404, 422)
    with pytest.raises(ApiError) as e:
        reviewer_api.post("/alert-rules", rule)
    assert e.value.status == 403
    r = api.post("/alert-rules", rule)
    assert r["min_severity"] == "high" and r["channel"]["slug"] == "ops-hook"
    listing = reviewer_api.get("/alert-rules")
    assert [x["slug"] for x in listing["items"]] == ["critical"]
    assert {e["id"] for e in listing["events"]} == {
        "finding.opened",
        "finding.acknowledged",
        "finding.resolved",
        "incident.opened",
        "incident.resolved",
        "deployment.unhealthy",
        "deployment.rolled_back",
        "key.ending",
    }

    assert api.request("PATCH", f"/alert-rules/{r['id']}", json={"min_severity": "critical"})[
        "min_severity"
    ] == ("critical")
    assert api.request("PATCH", f"/alert-channels/{ch['id']}", json={"enabled": False})["enabled"] is False
    api.request("DELETE", f"/alert-channels/{ch['id']}")
    assert reviewer_api.get("/alert-rules")["items"] == []  # rules go with their channel

    actions = {e["action"] for e in api.get("/audit-events")["items"]}
    assert {"alert_channel.create", "alert_channel.update", "alert_channel.delete"} <= actions
    assert {"alert_rule.create", "alert_rule.update"} <= actions


def test_test_button_signs_webhooks_and_reports_receiver_errors(api, reviewer_api, receiver, secrets_env):
    ch = _webhook(api, receiver)
    res = api.post(f"/alert-channels/{ch['id']}/test")
    assert res["ok"] is True and res["status"] == 200
    (req,) = receiver.requests
    _verify(req)
    assert req.headers["X-AgentRel-Event"] == "alert.test"
    assert req.headers["X-AgentRel-Delivery"] == req.json["delivery_id"] == str(res["delivery_id"])
    assert req.json["schema"] == "agentrel.alert.v1" and req.json["channel"]["slug"] == "ops-hook"

    receiver.answers = [400]
    res = api.post(f"/alert-channels/{ch['id']}/test")
    assert res["ok"] is False and res["status"] == 400 and "receiver answered 400" in res["error"]

    with pytest.raises(ApiError) as e:
        reviewer_api.post(f"/alert-channels/{ch['id']}/test")
    assert e.value.status == 403

    # a missing secret is a configuration error, reported without contacting the receiver
    api.request(
        "PATCH",
        f"/alert-channels/{ch['id']}",
        json={"config": {"url": receiver.url("/ops-hook"), "signing_secret_ref": "secret:NOT_SET"}},
    )
    res = api.post(f"/alert-channels/{ch['id']}/test")
    assert res["ok"] is False and "AGENTREL_SECRET_NOT_SET" in res["error"] and len(receiver.requests) == 2

    history = reviewer_api.get("/alert-deliveries", params={"channel_id": ch["id"]})["items"]
    assert [d["status"] for d in history] == ["failed", "failed", "sent"]  # newest first
    assert history[2]["event_type"] == "alert.test" and history[2]["title"] == "Test alert"


def test_slack_and_email_channels(api, receiver, monkeypatch):
    from agentrel_api.core.config import get_settings

    monkeypatch.setenv("AGENTREL_SECRET_SLACK_OPS", receiver.url("/services/T0/B0/x"))
    slack = api.post(
        "/alert-channels",
        {"slug": "slack-ops", "name": "#ops", "kind": "slack", "config": {"url_ref": "secret:SLACK_OPS"}},
    )
    assert "services" not in slack["destination"]  # the webhook URL is a credential
    assert api.post(f"/alert-channels/{slack['id']}/test")["ok"] is True
    (req,) = receiver.requests
    assert req.path == "/services/T0/B0/x"
    assert req.json["text"] == "[AgentReliability] Test alert" and req.json["blocks"][0]["type"] == "section"

    mail = api.post(
        "/alert-channels",
        {"slug": "oncall", "name": "On-call", "kind": "email", "config": {"to": ["oncall@x.io"]}},
    )
    res = api.post(f"/alert-channels/{mail['id']}/test")
    assert res["ok"] is False and "AGENTREL_SMTP_HOST" in res["error"]

    with SmtpSink() as sink:
        s = get_settings()
        monkeypatch.setattr(s, "smtp_host", "127.0.0.1")
        monkeypatch.setattr(s, "smtp_port", sink.port)
        monkeypatch.setattr(s, "smtp_starttls", False)
        assert api.post(f"/alert-channels/{mail['id']}/test")["ok"] is True
        (msg,) = sink.messages
        assert msg["Subject"] == "[AgentReliability] Test alert" and msg["To"] == "oncall@x.io"
        assert "The channel works." in msg.get_payload()

        api.request("PATCH", f"/alert-channels/{mail['id']}", json={"config": {"to": ["reject@x.io"]}})
        res = api.post(f"/alert-channels/{mail['id']}/test")
        assert res["ok"] is False and "refused" in res["error"]


def test_findings_alert_matching_channels_once_with_retries(
    api,
    reviewer_api,
    worker,
    online,  # noqa: F811 - the fixture imported above
    receiver,
    secrets_env,
    monkeypatch,
):
    from agentrel_api.core.config import get_settings

    monkeypatch.setattr(get_settings(), "alert_max_attempts", 3)
    agent_id = api.agent("customer-service")["id"]
    ops, other = _webhook(api, receiver, "ops"), _webhook(api, receiver, "other")
    events = ["finding.opened", "finding.acknowledged", "finding.resolved"]
    base = {"channel_id": ops["id"], "events": events}
    api.post("/alert-rules", {**base, "slug": "crit", "name": "Critical", "min_severity": "critical"})
    # a second rule to the same channel must not double the alert
    api.post("/alert-rules", {**base, "slug": "cs", "name": "CS agent", "agent_ids": [agent_id]})
    # a rule for another channel whose agent filter does not match sends nothing
    api.post(
        "/alert-rules",
        {
            "slug": "other",
            "name": "Other",
            "channel_id": other["id"],
            "events": events,
            "min_severity": "low",
            "agent_ids": [
                api.post(
                    "/agents",
                    {"slug": "billing", "name": "Billing", "risk_level": "low", "agent_type": "rag"},
                )["id"]
            ],
        },
    )

    _monitor(api)
    now = datetime.now(UTC)
    for i in range(10):
        _ingest(
            api,
            online["1.0.0"],
            now - timedelta(minutes=30, seconds=-i),
            {"amount": 15000, "approval_id": "AP-1"},
        )
    receiver.answers = [503]  # the receiver is down once
    for i in range(10):
        _ingest(
            api,
            online["2.0.0"],
            now - timedelta(minutes=9, seconds=-i),
            {"amount": 15000, "approval_id": None},
        )
    worker.drain()
    _jobs_due()
    worker.drain()

    live = {f["kind"]: f for f in api.get("/findings", params={"status": "live"})["items"]}
    crit, reg = live["critical_violation"], live["failure_rate_regression"]
    assert reg["severity"] == "high"
    deliveries = api.get("/alert-deliveries")["items"]
    assert all(d["channel"]["slug"] == "ops" for d in deliveries)  # nothing for "other"
    by_finding = {d["resource_id"]: d for d in deliveries}
    assert set(by_finding) == {crit["id"], reg["id"]} and len(deliveries) == 2
    assert by_finding[crit["id"]]["status"] == "sent" and all(d["status"] == "sent" for d in deliveries)
    assert sum(d["attempts"] for d in deliveries) == 3  # one retry after the 503

    assert all(r.path == "/ops" for r in receiver.requests)
    for r in receiver.requests:
        _verify(r)
    sent = {}
    for r in receiver.requests:
        sent.setdefault(r.headers["X-AgentRel-Delivery"], []).append(r.json)
    assert len(sent) == 2 and sorted(len(v) for v in sent.values()) == [1, 2]  # the retry reuses the id
    opened = next(v[0] for v in sent.values() if v[0]["finding"]["id"] == crit["id"])
    assert opened["event"] == "finding.opened" and opened["finding"]["severity"] == "critical"
    assert opened["finding"]["agent"]["slug"] == "customer-service"
    assert opened["url"].endswith(f"/findings/{crit['id']}")
    assert opened["event_id"] == f"finding.opened:{crit['id']}"

    # acknowledging and resolving alert too; more occurrences of a live finding do not
    _ingest(api, online["2.0.0"], now - timedelta(minutes=2), {"amount": 9000, "approval_id": None})
    worker.drain()
    reviewer_api.post(f"/findings/{crit['id']}/acknowledge", {"note": "looking"})
    reviewer_api.post(f"/findings/{crit['id']}/resolve", {"note": "rolled back to 1.0.0"})
    worker.drain()
    events_sent = [r.json["event"] for r in receiver.requests[3:]]
    assert events_sent == ["finding.acknowledged", "finding.resolved"]
    assert receiver.requests[-1].json["finding"]["resolution"]["note"] == "rolled back to 1.0.0"

    # a receiver that stays down: bounded retries, then failed; an admin can send it again
    receiver.default = 503
    _ingest(api, online["2.0.0"], now - timedelta(minutes=1), {"amount": 9000, "approval_id": None})
    for _ in range(3):
        worker.drain()
        _jobs_due()
    (failed,) = api.get("/alert-deliveries", params={"status": "failed"})["items"]
    assert (
        failed["attempts"] == 3
        and failed["response_status"] == 503
        and failed["event_type"] == "finding.opened"
    )
    with pytest.raises(ApiError) as e:
        reviewer_api.post(f"/alert-deliveries/{failed['id']}/retry")
    assert e.value.status == 403
    receiver.default = 200
    assert api.post(f"/alert-deliveries/{failed['id']}/retry")["status"] == "queued"
    worker.drain()
    again = api.get("/alert-deliveries", params={"resource_id": failed["resource_id"]})["items"][0]
    assert again["status"] == "sent" and again["attempts"] == 4
    with pytest.raises(ApiError) as e:
        api.post(f"/alert-deliveries/{failed['id']}/retry")
    assert e.value.status == 409


def test_a_rolled_back_change_sends_no_alert(api, receiver):
    from agentrel_api.core.db import session_scope
    from agentrel_api.modules.alerts import service as alerts
    from agentrel_api.modules.alerts.models import AlertDelivery
    from sqlalchemy import func, select

    ch = _webhook(api, receiver)
    api.post(
        "/alert-rules",
        {
            "slug": "all",
            "name": "All",
            "channel_id": ch["id"],
            "events": ["finding.opened"],
            "min_severity": "low",
        },
    )
    ws = api.get("/workspace")["id"]
    with pytest.raises(RuntimeError), session_scope() as db:
        assert (
            alerts.emit(
                db,
                ws,
                "finding.opened",
                resource_type="finding",
                resource_id="f-1",
                severity="high",
                agent_id=None,
                payload={},
            )
            == 1
        )
        raise RuntimeError("the finding change failed")
    with session_scope() as db:
        assert db.scalar(select(func.count()).select_from(AlertDelivery)) == 0
        # below the rule's severity nothing is written
        assert (
            alerts.emit(
                db,
                ws,
                "finding.opened",
                resource_type="finding",
                resource_id="f-2",
                severity=None,
                agent_id=None,
                payload={},
            )
            == 0
        )


@pytest.mark.parametrize("b_answer", [200, 503])
def test_a_worker_that_lost_its_delivery_job_does_not_record_its_failure(
    api,
    worker,
    online,  # noqa: F811 - the fixture imported above
    receiver,
    secrets_env,
    monkeypatch,
    b_answer,
):
    """Worker A's lease runs out while it waits on the receiver; worker B takes the job over.
    A's late answer (a refusal) must not mark the delivery failed: not when B sent it (200),
    and not while B is still retrying (503), which would stop the retries."""
    from agentrel_api.core.db import session_scope, utcnow
    from agentrel_api.modules.alerts import service
    from agentrel_api.modules.alerts.senders import DeliveryError
    from agentrel_api.workers import queue
    from agentrel_api.workers.models import Job
    from sqlalchemy import update

    ops = _webhook(api, receiver, "ops")
    api.post(
        "/alert-rules",
        {
            "slug": "crit",
            "name": "Critical",
            "channel_id": ops["id"],
            "events": ["finding.opened"],
            "min_severity": "critical",
        },
    )
    _monitor(api)
    receiver.answers = [503, b_answer]  # the first attempt fails, so the delivery waits for a retry
    _ingest(api, online["2.0.0"], datetime.now(UTC), {"amount": 15000, "approval_id": None})
    worker.drain()
    _jobs_due()
    with session_scope() as s:
        a = queue.claim(s, "A", 60)
    assert a is not None and a.kind == "alert.deliver"

    real = service.send
    calls = []

    def send(kind, config, payload, delivery_id):
        calls.append(delivery_id)
        if len(calls) == 1:  # worker A, still waiting on the receiver
            with session_scope() as s:
                s.execute(update(Job).where(Job.id == a.id).values(lease_expires_at=utcnow()))
            with session_scope() as s:
                b = queue.claim(s, "B", 60)
            assert b is not None and b.id == a.id
            with contextlib.suppress(RuntimeError):  # 503: B's job will be retried
                service.handle_deliver(b)  # B's own attempt
            raise DeliveryError("receiver answered 400", retryable=False, status=400)
        return real(kind, config, payload, delivery_id)

    monkeypatch.setattr(service, "send", send)
    service.handle_deliver(a)
    (d,) = api.get("/alert-deliveries")["items"]
    if b_answer == 200:
        assert d["status"] == "sent", d
    else:
        assert d["status"] != "failed" and d["response_status"] == 503, d
