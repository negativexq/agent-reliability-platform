"""The audit log shows when it was changed behind the platform's back (ADR-0033). The tests change
it as someone with full access to the database would: with the triggers off."""

import json
import threading

import pytest
from agentrel_api.core.config import get_settings
from agentrel_api.core.db import get_engine, session_scope
from agentrel_api.modules.audit import chain
from agentrel_api.workers.runner import Worker, schedule_periodic
from agentrel_cli.main import app as cli
from sqlalchemy import text
from typer.testing import CliRunner

pytestmark = pytest.mark.integration
SEED = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="  # a fixed test seed: 32 bytes 0..31


@pytest.fixture
def signing(monkeypatch):
    monkeypatch.setattr(get_settings(), "attestation_key", SEED)
    monkeypatch.setattr(get_settings(), "attestation_key_id", "test-key")


@pytest.fixture
def log(api):
    for i in range(6):
        api.post("/agents", {"slug": f"a{i}", "name": f"a{i}", "risk_level": "low", "agent_type": "rag"})
    return api.get("/audit-chain")["entries"]


def attack(*statements, **params):
    with get_engine().begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))  # no trigger, no foreign key
        for s in statements:
            c.execute(text(s), params)


def found(api):
    r = api.get("/audit-chain/verify")
    return r["status"], [(p["kind"], p["seq"]) for p in r["problems"]]


def test_every_entry_gets_its_place_and_the_list_shows_it(api, log):
    assert log >= 6 and found(api) == ("intact", [])
    page = api.get("/audit-events", params={"limit": 3})["items"]
    assert [e["seq"] for e in page] == [log, log - 1, log - 2] and len(page[0]["hash"]) == 64
    assert api.get("/audit-chain")["head"] == page[0]["hash"]


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        ("UPDATE audit_events SET actor='someone-else@x.test' WHERE id=:id", ("changed", 3)),
        ('UPDATE audit_events SET data=\'{"slug": "other"}\' WHERE id=:id', ("changed", 3)),
        (
            "UPDATE audit_events SET created_at=created_at + interval '1 microsecond' WHERE id=:id",
            ("changed", 3),
        ),
        ("DELETE FROM audit_events WHERE id=:id", ("missing", 3)),
        ("DELETE FROM audit_chain WHERE event_id=:id", ("missing", 3)),
        (
            "INSERT INTO audit_events (id, workspace_id, actor, action, resource_type, resource_id, data, "
            "created_at) SELECT gen_random_uuid(), workspace_id, actor, 'release.review', resource_type, "
            "resource_id, data, created_at FROM audit_events WHERE id=:id",
            ("unchained", 0),
        ),
    ],
)
def test_a_change_behind_the_platforms_back_is_named(api, log, statement, expected):
    third = next(e for e in api.get("/audit-events")["items"] if e["seq"] == 3)
    attack(statement, id=third["id"])
    status, problems = found(api)
    assert status == "broken" and expected in problems


ANEW = """DO $$ DECLARE e audit_events; BEGIN
    DELETE FROM audit_chain;
    FOR e IN SELECT ev.* FROM audit_events ev ORDER BY created_at, id LOOP
        PERFORM agentrel_audit_append(e);
    END LOOP; END $$"""


def test_a_chain_computed_anew_is_caught_by_its_signature(api, log, signing):
    envelope = api.post("/audit-chain/checkpoints")
    assert api.post("/audit-chain/checkpoints") == envelope  # nothing new: the same one
    api.post("/agents", {"slug": "later", "name": "later", "risk_level": "low", "agent_type": "rag"})
    r = api.get("/audit-chain/verify")
    assert (r["status"], r["signed_seq"], r["entries"]) == ("intact", log, log + 1)

    attack("UPDATE audit_events SET actor='nobody@x.test' WHERE action='agent.create'", ANEW)
    status, problems = found(api)
    assert status == "broken" and problems == [("rewritten", log)]


def test_a_checkpoint_kept_outside_catches_who_deletes_the_platforms_own(api, client, log, signing, tmp_path):
    keys = api.get("/attestation-keys")
    trusted = f"{keys[0]['key_id']}={keys[0]['public_key']}"
    kept = tmp_path / "kept.json"
    kept.write_text(json.dumps(api.post("/audit-chain/checkpoints")))
    attack(
        "DELETE FROM audit_checkpoints",
        "DELETE FROM audit_events WHERE id IN (SELECT event_id FROM audit_chain WHERE seq > 4)",
        "DELETE FROM audit_chain WHERE seq > 4",
    )
    assert found(api) == ("intact", [])  # the platform alone cannot know: this is what the copy is for

    saved = tmp_path / "log.json"
    ws = api.get("/audit-chain")["workspace_id"]
    doc = {"workspace": ws, "checkpoints": [], "entries": api.get("/audit-chain/entries")}
    saved.write_text(json.dumps(doc))
    run = CliRunner().invoke(
        cli, ["audit", "verify", str(saved), "--checkpoint", str(kept), "--key", trusted]
    )
    assert run.exit_code == 1 and f"covers {log} entries, the log has only 4" in run.output
    run = CliRunner().invoke(cli, ["audit", "verify", str(saved)])
    assert run.exit_code == 0 and "no signature was checked" in run.output
    run = CliRunner().invoke(cli, ["audit", "verify", str(saved), "--checkpoint", str(kept)])
    assert run.exit_code == 2 and "needs the key" in run.output


def test_the_exported_text_gives_the_hashes(api, log):
    from agentrel_guardrails.audit_chain import GENESIS, link

    rows = api.get("/audit-chain/entries", params={"limit": 4})
    rows += api.get("/audit-chain/entries", params={"after": 4})
    prev = GENESIS
    for i, e in enumerate(rows, 1):
        prev = link(prev, e["payload"])
        assert (e["seq"], e["hash"]) == (i, prev)
        assert json.loads(e["payload"])["seq"] == i
    assert len(rows) == log


def test_the_worker_signs_and_only_when_something_was_added(api, log, signing):
    schedule_periodic()
    Worker(concurrency=1).drain()
    state = api.get("/audit-chain")
    assert state["signing"] and state["checkpoint"]["seq"] == state["entries"]
    chain.sweep()
    assert len(api.get("/audit-chain/checkpoints")) == 1


def test_without_a_key_the_log_is_chained_but_not_signed(client, api, log):
    state = api.get("/audit-chain")
    assert not state["signing"] and state["checkpoint"] is None
    chain.sweep()
    assert found(api) == ("intact", [])
    with pytest.raises(Exception, match="AGENTREL_ATTESTATION_KEY"):
        api.post("/audit-chain/checkpoints")


def test_a_key_the_platform_no_longer_knows_is_no_pass(api, log, signing, monkeypatch):
    api.post("/audit-chain/checkpoints")
    monkeypatch.setattr(get_settings(), "attestation_key_id", "new-key")
    r = api.get("/audit-chain/verify")
    assert (r["status"], r["unknown_keys"]) == ("incomplete", ["test-key"])


def test_many_writers_make_one_chain(api, log):
    """Entries written at once, each transaction also holding rows others want: no gap, no deadlock."""
    errors = []

    def write(n):
        try:
            for i in range(15):
                with session_scope() as db:
                    db.execute(
                        text(
                            "INSERT INTO audit_events (id, workspace_id, actor, action, resource_type, "
                            "resource_id, data, created_at) SELECT gen_random_uuid(), id, :a, 't', 't', 't', "
                            "'{}', now() FROM workspaces LIMIT 1"
                        ),
                        {"a": f"{n}-{i}"},
                    )
                    db.execute(
                        text("SELECT 1 FROM agents WHERE slug = :s FOR UPDATE"), {"s": f"a{(n + i) % 2}"}
                    )
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(n,)) for n in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    r = api.get("/audit-chain/verify")
    assert (r["status"], r["entries"]) == ("intact", log + 120)


def test_an_entry_that_is_rolled_back_leaves_no_gap(api, log):
    with pytest.raises(RuntimeError), session_scope() as db:
        db.execute(
            text(
                "INSERT INTO audit_events (id, workspace_id, actor, action, resource_type, resource_id, "
                "data, created_at) SELECT gen_random_uuid(), id, 'x', 't', 't', 't', '{}', now() "
                "FROM workspaces LIMIT 1"
            )
        )
        raise RuntimeError
    api.post("/agents", {"slug": "next", "name": "n", "risk_level": "low", "agent_type": "rag"})
    assert found(api) == ("intact", []) and api.get("/audit-chain")["entries"] == log + 1


def test_the_chain_itself_cannot_be_changed_through_the_platforms_connection(api, log):
    for t in ("audit_chain", "audit_checkpoints"):
        with get_engine().connect() as c:
            n = c.scalar(text("SELECT count(*) FROM pg_trigger WHERE tgname = :t"), {"t": f"{t}_immutable"})
            assert n == 1
    with pytest.raises(Exception, match="immutable"), get_engine().begin() as c:
        c.execute(text("UPDATE audit_chain SET hash = repeat('0', 64)"))
