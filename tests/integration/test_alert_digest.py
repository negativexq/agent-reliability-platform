"""Many alerts at once reach people as one message (ADR-0019), and a critical one is not held back."""

import threading
from uuid import uuid4

import pytest
from agentrel_api.core.config import get_settings
from agentrel_api.core.db import get_engine, session_scope
from agentrel_api.modules.alerts import service
from agentrel_api.modules.alerts.models import AlertChannel, AlertDelivery
from sqlalchemy import select, text

from tests.integration.test_alerts import _jobs_due, _webhook, receiver, secrets_env  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
def slack(api, receiver, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "alert_burst", 3)
    monkeypatch.setenv("AGENTREL_SECRET_SLACK_OPS", receiver.url("/slack"))
    body = {"slug": "slack-ops", "name": "#ops", "kind": "slack", "config": {"url_ref": "secret:SLACK_OPS"}}
    ch = api.post("/alert-channels", body)
    _rule(api, ch)
    return ch


def _rule(api, ch):
    body = {"slug": f"all-{ch['slug']}", "name": "All", "channel_id": ch["id"], "events": ["finding.opened"]}
    api.post("/alert-rules", {**body, "min_severity": "low"})


def _emit(db, title, severity="high", resource=None):
    finding = {"title": title, "severity": severity, "agent": {"slug": "a"}, "monitor": {"slug": "m"}}
    return service.emit(
        db,
        db.scalar(select(AlertChannel.workspace_id).limit(1)),
        "finding.opened",
        resource_type="finding",
        resource_id=resource or uuid4(),
        severity=severity,
        agent_id=None,
        payload={"finding": finding, "url": f"http://console/findings/{title}"},
    )


def _open(*titles, severity="high"):
    for title in titles:
        with session_scope() as db:
            _emit(db, title, severity)


def _texts(receiver):  # noqa: F811
    return [
        r.json["text"].removeprefix("[AgentReliability] ") for r in receiver.requests if r.path == "/slack"
    ]


def test_after_its_share_a_channel_gets_one_message_for_the_rest(api, slack, receiver, worker):  # noqa: F811
    _open("a", "b", "c", "d", "e<!channel>")
    _open("small", severity="low")
    worker.drain()
    assert _texts(receiver) == ["HIGH a", "HIGH b", "HIGH c"]  # the rest waits for its window

    _open("worst", severity="critical")  # and a flood of small ones does not hold back this one
    worker.drain()
    assert _texts(receiver)[3:] == ["CRITICAL worst"]

    receiver.answers = [503]
    _jobs_due()
    worker.drain()
    _open("later")  # while it is being tried again, what comes next is not added to it
    _jobs_due()
    worker.drain()
    first, again, second = receiver.requests[4:]
    assert first.json == again.json and first.json["text"].endswith("3 more alerts: 2 high, 1 low")
    said = first.json["blocks"][1]["text"]["text"].splitlines()
    assert said[1:4] == ["HIGH opened: d", "HIGH opened: e&lt;!channel&gt;", "LOW opened: small"]
    assert said[-1].endswith("/alerts") and second.json["text"].endswith("1 more alert: 1 high")

    page = api.get("/alert-deliveries")["items"]
    digest = next(d for d in page if d["title"] == "3 more alerts: 2 high, 1 low")
    grouped = api.get("/alert-deliveries?status=grouped")["items"]
    assert [d["title"] for d in grouped] == ["later", "small", "e<!channel>", "d"]
    assert {d["digest_id"] for d in grouped[1:]} == {digest["id"]} != {grouped[0]["digest_id"]}
    assert digest["status"] == "sent" and digest["severity"] == "high" and digest["attempts"] == 2


def test_the_share_comes_back_with_time_and_the_limit_can_be_turned_off(slack, receiver, worker, monkeypatch):  # noqa: F811
    _open(*"abcd")
    with get_engine().begin() as c:
        c.execute(text("UPDATE alert_deliveries SET created_at = created_at - interval '11 minutes'"))
    _open("e")
    worker.drain()
    assert _texts(receiver) == ["HIGH a", "HIGH b", "HIGH c", "HIGH e"]
    monkeypatch.setattr(get_settings(), "alert_burst", 0)
    _open(*"fghi")
    worker.drain()
    assert len(_texts(receiver)) == 8


def test_a_program_gets_every_event(api, slack, receiver, worker, secrets_env):  # noqa: F811
    _rule(api, _webhook(api, receiver))
    _open(*"abcdef")
    worker.drain()
    hooks = [r.json["finding"]["title"] for r in receiver.requests if r.path == "/ops-hook"]
    assert hooks == list("abcdef") and len(_texts(receiver)) == 3


def test_an_event_written_twice_leaves_no_empty_message(api, slack, receiver, worker):  # noqa: F811
    same = uuid4()
    _open(*"abc")
    for _ in range(2):
        with session_scope() as db:
            _emit(db, "same", resource=same)
    _jobs_due()
    worker.drain()
    with session_scope() as db:  # its digest is sent, so the same event again asks for a new one
        _emit(db, "same", resource=same)
    _jobs_due()
    worker.drain()
    assert _texts(receiver)[3:] == ["1 more alert: 1 high"]
    with session_scope() as db:
        assert len(db.scalars(select(AlertDelivery)).all()) == 5


def test_an_alert_that_is_being_written_goes_out_with_the_digest_it_joined(api, slack, receiver, worker):  # noqa: F811
    """The digest is sent while a transaction that added to it has not committed yet."""
    _open(*"abcd")
    worker.drain()
    _jobs_due()
    sending = threading.Thread(target=worker.drain)
    with session_scope() as db:
        _emit(db, "in flight")
        db.flush()
        sending.start()
        sending.join(1.5)
        assert sending.is_alive()  # it waits for this one
    sending.join(20)
    assert _texts(receiver)[3:] == ["2 more alerts: 2 high"]
