# ruff: noqa: F811 - pytest fixtures imported from the online evaluation tests
"""Production traces are kept only as long as the workspace says, and can be deleted on request
(one trace, or everything of one end user or conversation). Evaluation traces, check results and
findings are evidence and stay. Synthetic data only."""

import secrets
from datetime import UTC, datetime, timedelta

import pytest
from agentrel_api.core.config import get_settings
from agentrel_api.core.db import get_engine
from agentrel_cli.client import ApiError
from sqlalchemy import text

from tests.integration.test_online_evaluation import _monitor, online  # noqa: F401

pytestmark = pytest.mark.integration
PII = {"type": "pii_leak", "control": "pii_leak", "severity": "critical"}


def _ts(t):
    return t.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _ingest(api, version_id, *, session=None, user=None, reply="İade tamamlandı."):
    tid, now = secrets.token_hex(16), datetime.now(UTC)
    attrs = {"input.message": "iade", "output.message": reply}
    if session:
        attrs["session.id"] = session
    if user:
        attrs["user.id"] = user
    spans = [
        {
            "trace_id": tid,
            "span_id": secrets.token_hex(8),
            "name": "cs-agent.turn",
            "kind": "agent",
            "status": "ok",
            "start_time": _ts(now),
            "end_time": _ts(now + timedelta(milliseconds=200)),
            "attributes": attrs,
        }
    ]
    api.post("/traces/ingest", {"spans": spans, "agent_version_id": version_id})
    return tid


def _age(trace_id, days):
    """Backdates when the platform stored a trace (as if it arrived `days` ago)."""
    from agentrel_api.core.db import session_scope

    with session_scope() as db:
        db.execute(
            text("UPDATE traces SET created_at = now() - make_interval(days => :d) WHERE trace_id = :t"),
            {"d": days, "t": trace_id},
        )


def _span_count(trace_id):
    from agentrel_api.core.db import session_scope

    with session_scope() as db:
        return db.execute(text("SELECT count(*) FROM spans WHERE trace_id = :t"), {"t": trace_id}).scalar()


def _gone(api, trace_id):
    with pytest.raises(ApiError, match="404"):
        api.get(f"/traces/{trace_id}")
    return _span_count(trace_id) == 0


def _audit(api, action):
    return [e for e in api.get("/audit-events")["items"] if e["action"] == action]


def test_only_an_admin_sets_how_long_traces_are_kept(api, reviewer_api):
    kept = {"trace_retention_days": None, "check_retention_days": None}
    assert api.get("/workspace/retention") == kept
    with pytest.raises(ApiError, match="403"):
        reviewer_api.put("/workspace/retention", {"trace_retention_days": 30})
    for bad in (0, 6, 3651):
        with pytest.raises(ApiError, match="422"):
            api.put("/workspace/retention", {"trace_retention_days": bad})
    assert api.put("/workspace/retention", {"trace_retention_days": 30}) == kept | {
        "trace_retention_days": 30
    }
    assert reviewer_api.get("/workspace/retention") == kept | {"trace_retention_days": 30}
    (ev,) = _audit(api, "workspace.retention")
    assert ev["data"].items() >= {"trace_retention_days": 30}.items()
    assert api.put("/workspace/retention", {"trace_retention_days": None}) == kept


def test_expired_production_traces_are_deleted_and_evidence_stays(api, worker, online):
    from agentrel_api.workers.runner import schedule_periodic

    _monitor(api, assertions=[PII])
    old = _ingest(api, online["2.0.0"], session="s-old", reply="Kartınız 4111111111111111.")
    recent = _ingest(api, online["2.0.0"], session="s-old")
    worker.drain()
    assert api.get("/online-evaluations", params={"trace_id": old})["items"]
    _age(old, 40)

    # nothing expires while the workspace keeps traces forever
    schedule_periodic(now=datetime.now(UTC))
    worker.drain()
    assert api.get(f"/traces/{old}")

    api.put("/workspace/retention", {"trace_retention_days": 30})
    schedule_periodic(now=datetime.now(UTC) + timedelta(hours=1))
    worker.drain()
    assert _gone(api, old)
    assert api.get(f"/traces/{recent}")  # younger than the retention period
    (s,) = [x for x in api.get("/sessions")["items"] if x["session_id"] == "s-old"]
    assert s["trace_count"] == 1  # the conversation summary follows its traces
    # the check result is evidence: it stays, holding masked previews only
    (e,) = api.get("/online-evaluations", params={"trace_id": old})["items"]
    assert e["status"] == "failed" and "4111111111111111" not in str(e)
    (ev,) = _audit(api, "traces.expire")
    assert ev["data"].items() >= {"trace_retention_days": 30, "traces": 1, "spans": 1}.items()


def test_the_sweep_is_queued_once_an_hour(db):
    from agentrel_api.core.db import session_scope
    from agentrel_api.workers.runner import schedule_periodic

    at = datetime(2026, 12, 4, 10, 15, tzinfo=UTC)
    schedule_periodic(now=at)
    schedule_periodic(now=at + timedelta(minutes=40))
    schedule_periodic(now=at + timedelta(minutes=50))
    with session_scope() as d:
        kinds = d.execute(text("SELECT dedupe_key FROM jobs WHERE kind = 'retention.sweep'")).scalars().all()
    assert sorted(kinds) == ["retention.sweep:2026-12-04T10", "retention.sweep:2026-12-04T11"]


def test_evaluation_traces_are_never_expired(api, worker, online):
    from agentrel_api.core.db import session_scope
    from agentrel_api.workers.runner import schedule_periodic

    with session_scope() as db:
        db.execute(
            text(
                "INSERT INTO traces (id, created_at, workspace_id, trace_id, source, root_name, status,"
                " span_count, revision, attributes, models)"
                " SELECT gen_random_uuid(), now() - interval '400 days', id, :t, 'evaluation', 'case', 'ok',"
                " 0, 0, '{}', '[]' FROM workspaces"
            ),
            {"t": "e" * 32},
        )
    api.put("/workspace/retention", {"trace_retention_days": 7})
    schedule_periodic(now=datetime.now(UTC))
    worker.drain()
    assert api.get(f"/traces/{'e' * 32}")


def test_an_admin_deletes_one_production_trace(api, reviewer_api, worker, online):
    tid = _ingest(api, online["2.0.0"], session="s-one")
    other = _ingest(api, online["2.0.0"], session="s-one")
    with pytest.raises(ApiError, match="403"):
        reviewer_api.request("DELETE", f"/traces/{tid}")
    with pytest.raises(ApiError, match="404"):
        api.request("DELETE", f"/traces/{'0' * 32}")
    assert api.request("DELETE", f"/traces/{tid}") == {"traces": 1, "spans": 1, "sessions_updated": 1}
    assert _gone(api, tid)
    assert api.get(f"/traces/{other}")
    (s,) = [x for x in api.get("/sessions")["items"] if x["session_id"] == "s-one"]
    assert s["trace_count"] == 1
    (ev,) = _audit(api, "traces.delete")
    assert ev["data"].items() >= {"by": "trace_id", "traces": 1, "spans": 1}.items()


def test_a_test_run_trace_cannot_be_deleted(api):
    from agentrel_api.core.db import session_scope

    with session_scope() as db:
        db.execute(
            text(
                "INSERT INTO traces (id, created_at, workspace_id, trace_id, source, root_name, status,"
                " span_count, revision, attributes, models)"
                " SELECT gen_random_uuid(), now(), id, :t, 'evaluation', 'case', 'ok', 0, 0, '{}', '[]'"
                " FROM workspaces"
            ),
            {"t": "e" * 32},
        )
    with pytest.raises(ApiError, match="409"):
        api.request("DELETE", f"/traces/{'e' * 32}")


def test_everything_of_one_end_user_is_deleted_on_request(api, worker, online):
    """An erasure request names the end user. Their conversations go entirely, also the turns
    that did not repeat the user id; nobody else's traces are touched."""
    first = _ingest(api, online["2.0.0"], session="conv-1", user="u-42")
    second = _ingest(api, online["2.0.0"], session="conv-1")  # same conversation, no user id
    alone = _ingest(api, online["2.0.0"], user="u-42")  # no conversation
    other = _ingest(api, online["2.0.0"], session="conv-2", user="u-7")

    for bad in ({}, {"user_id": "u-42", "session_id": "conv-1"}, {"user_id": ""}):
        with pytest.raises(ApiError, match="422"):
            api.post("/traces/deletions", bad)
    out = api.post("/traces/deletions", {"user_id": "u-42"})
    assert out == {"traces": 3, "spans": 3, "sessions_updated": 1}
    for tid in (first, second, alone):
        assert _gone(api, tid)
    assert api.get(f"/traces/{other}")
    assert "conv-1" not in {x["session_id"] for x in api.get("/sessions")["items"]}
    (ev,) = _audit(api, "traces.delete")
    assert ev["data"].items() >= {"by": "user_id", "traces": 3, "spans": 3}.items()
    assert "u-42" not in str(_audit(api, "traces.delete"))  # the request is not a new copy

    assert api.post("/traces/deletions", {"session_id": "conv-2"})["traces"] == 1
    assert _gone(api, other)


TCKN, OTHER = "10000000146", "12345678950"  # valid check digits, nobody's


def test_someone_whose_id_is_stored_masked_can_still_be_deleted(api, worker, online, monkeypatch):
    """A national id is masked before it is stored, and then everyone with one looks the same."""
    version = online["2.0.0"]
    before = _ingest(api, version, user=TCKN)  # no key yet: whose it is cannot be told any more
    monkeypatch.setattr(get_settings(), "identity_key", "an identity key for this test")
    mine = _ingest(api, version, session="conv-a", user=TCKN)
    turn = _ingest(api, version, session="conv-a")
    theirs = _ingest(api, version, session="conv-b", user=OTHER)
    assert api.get("/sessions?user_id=[TR_NATIONAL_ID]")["items"]  # both are stored under one text
    with get_engine().connect() as c:
        rows = str(c.execute(text("SELECT user_id, user_key FROM traces")).all())
    assert TCKN not in rows and OTHER not in rows

    # the masked text is nobody's name
    with pytest.raises(ApiError, match="masked id"):
        api.post("/traces/deletions", {"user_id": "[TR_NATIONAL_ID]"})
    out = api.post("/traces/deletions", {"user_id": TCKN})
    assert out == {"traces": 2, "spans": 2, "sessions_updated": 1, "not_told_apart": 1}
    assert _gone(api, mine) and _gone(api, turn)
    assert api.get(f"/traces/{theirs}") and api.get(f"/traces/{before}")

    # without the key: nothing is found, and the answer says that something is there
    monkeypatch.setattr(get_settings(), "identity_key", None)
    out = api.post("/traces/deletions", {"user_id": OTHER})
    assert out["traces"] == 0 and out["not_told_apart"] == 2


def test_a_masked_conversation_id_does_not_pull_in_other_people(api, worker, online, monkeypatch):
    monkeypatch.setattr(get_settings(), "identity_key", "an identity key for this test")
    mine = _ingest(api, online["2.0.0"], session=TCKN, user=TCKN)
    theirs = _ingest(api, online["2.0.0"], session=OTHER, user=OTHER)  # one conversation, as stored
    with pytest.raises(ApiError, match="end user"):
        api.post("/traces/deletions", {"session_id": TCKN})
    assert api.post("/traces/deletions", {"user_id": TCKN})["traces"] == 1
    assert _gone(api, mine) and api.get(f"/traces/{theirs}")


def test_a_sender_cannot_say_whose_key_a_trace_has(api, worker, online, monkeypatch):
    from agentrel_api.modules.tracing.normalize import normalize_span

    span = {
        "trace_id": "a" * 32,
        "span_id": "b" * 16,
        "name": "x",
        "start_time": "2026-01-01T00:00:00Z",
        "attributes": {"user.id": "u-1", "agentrel.user_key": "forged"},
    }
    assert "agentrel.user_key" not in normalize_span(span)["attributes"]


def test_what_the_model_proxy_saw_goes_after_the_same_time(api, online):
    import uuid

    from agentrel_api.core.db import session_scope
    from agentrel_api.modules.agents.models import Agent, AgentVersion
    from agentrel_api.modules.model_proxy.models import ModelRequest
    from agentrel_api.modules.tracing.models import Trace
    from sqlalchemy import select
    from sqlalchemy.exc import DBAPIError

    version_id = online["2.0.0"]
    ids = {}
    with session_scope() as db:
        version = db.get(AgentVersion, version_id)
        agent_id, ws = version.agent_id, db.get(Agent, version.agent_id).workspace_id
        evaluated = "e" * 32
        db.add(Trace(workspace_id=ws, trace_id=evaluated, source="evaluation", started_at=datetime.now(UTC)))
        for name, trace_id, days in (("old", "a" * 32, 40), ("new", "b" * 32, 0), ("run", evaluated, 40)):
            r = ModelRequest(
                workspace_id=ws,
                agent_id=agent_id,
                instance=uuid.uuid4(),
                request_id=uuid.uuid4(),
                sent_at=datetime.now(UTC),
                received_at=datetime.now(UTC) - timedelta(days=days),
                trace_id=trace_id,
                kind="generation",
                path="chat/completions",
                bytes=1,
                found=[],
            )
            db.add(r)
            db.flush()
            ids[name] = r.id
    for statement in ("DELETE FROM model_requests", "UPDATE model_requests SET bytes = 2"):
        with pytest.raises(DBAPIError, match="immutable"), session_scope() as db:
            db.execute(text(statement))  # a fresh record cannot be made to disappear

    api.put("/workspace/retention", {"trace_retention_days": 30})
    from agentrel_api.modules.tracing.retention import handle_sweep

    handle_sweep(None)
    with session_scope() as db:
        assert set(db.scalars(select(ModelRequest.id))) == {ids["new"], ids["run"]}
    assert _audit(api, "traces.expire")[0]["data"]["model_requests"] == 1
