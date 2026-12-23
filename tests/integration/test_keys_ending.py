"""Whoever can replace a key hears of its end before it comes (ADR-0043): the console, the key's own answers
and the channels say it."""

from datetime import timedelta

import pytest
from agentrel_api.core.auth import ends_soon, notice_from
from agentrel_api.core.db import session_scope, utcnow
from agentrel_api.modules.gateways.models import GatewayKey
from agentrel_api.modules.identity import ending
from agentrel_api.modules.identity.models import ApiKey
from agentrel_guardrails import receipts as rc
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import update

from tests.conftest import api_for
from tests.integration.test_alerts import _webhook, receiver, secrets_env  # noqa: F401
from tests.integration.test_mcp import recorded, tool

pytestmark = pytest.mark.integration
DAY = timedelta(days=1)


def _move(key_id: str, made: timedelta, ends: timedelta) -> None:
    now = utcnow()
    with session_scope() as db:
        db.execute(
            update(ApiKey).where(ApiKey.id == key_id).values(created_at=now + made, expires_at=now + ends)
        )


def test_the_notice_is_two_weeks_or_a_quarter_of_a_short_life():
    now = utcnow()
    assert notice_from(now, now + 90 * DAY) == now + 76 * DAY
    assert notice_from(now, now + 4 * DAY) == now + 3 * DAY  # not from its first minute on
    made = now - 80 * DAY
    assert ends_soon(made, now + 10 * DAY, now) and not ends_soon(made, now + 15 * DAY, now)
    # just ended: what still uses it fails now; long ended: nobody waits for it
    assert ends_soon(made, now - 6 * DAY, now) and not ends_soon(made, now - 8 * DAY, now)
    assert not ends_soon(made, None, now)


def test_the_key_and_the_list_say_that_it_ends(client, api, reviewer_api, capsys):
    made = api.post("/api-keys", {"name": "nightly", "expires_in_days": 90})
    head = {"Authorization": f"Bearer {made['key']}"}
    r = client.get("/api/v1/me", headers=head)
    assert "X-AgentRel-Key-Ends" not in r.headers and r.json()["key_ends_at"] is None
    _move(made["id"], -80 * DAY, 10 * DAY + timedelta(hours=1))
    r = client.get("/api/v1/me", headers=head)
    assert r.headers["X-AgentRel-Key-Ends"] == r.json()["key_ends_at"].replace("Z", "+00:00")
    assert recorded(tool(client, "whoami", key=made["key"])[1])["key_ends_at"]
    soon = {k["name"]: k["ends_soon"] for k in api.get("/api-keys")}
    assert soon["nightly"] and not soon["bootstrap-admin"]
    assert "nightly" not in {k["name"] for k in reviewer_api.get("/api-keys")}  # another member's key
    # the CLI says it once, on stderr: --json output stays what it was
    capsys.readouterr()
    cli = api_for(client, made["key"])
    cli.get("/agents")
    cli.get("/agents")
    out = capsys.readouterr()
    assert out.out == "" and out.err.count("warning: this API key ends on") == 1 and "in 10 days" in out.err
    api.request("DELETE", f"/api-keys/{made['id']}")
    assert not next(k for k in api.get("/api-keys") if k["name"] == "nightly")["ends_soon"]


def test_a_channel_hears_it_early_and_on_the_last_day(api, worker, receiver, secrets_env):  # noqa: F811
    ch = _webhook(api, receiver)
    rule = {"slug": "keys", "name": "Keys", "channel_id": ch["id"], "events": ["key.ending"]}
    api.post("/alert-rules", rule)
    api.post("/agents", {"slug": "pay", "name": "Pay", "risk_level": "low", "agent_type": "rag"})
    made = api.post("/api-keys", {"name": "nightly", "expires_in_days": 90})
    gone = api.post("/api-keys", {"name": "revoked", "expires_in_days": 90})
    api.post("/api-keys", {"name": "for ever"})
    public = {
        "key_id": "gw/1",
        "public_key": rc.public_key_b64(Ed25519PrivateKey.generate()),
        "custody": "kms",
        "valid_until": (utcnow() + 90 * DAY).isoformat(),
    }
    gw = api.post("/gateways", {"name": "gw", "agent": "pay", "keys": [public]})
    api.request("DELETE", f"/api-keys/{gone['id']}")

    def told(after: timedelta) -> list[tuple[str, str]]:
        """What arrives after the sweep of that day, and of the hour after it."""
        before = len(receiver.requests)
        for hour in (0, 1):
            ending.sweep(utcnow() + after + timedelta(hours=hour))
        worker.drain()
        said = [r.json for r in receiver.requests[before:]]
        assert all(s["event"] == "key.ending" for s in said)
        return sorted((s["key"]["what"], s["key"]["name"]) for s in said)

    both = [("API key", "nightly"), ("gateway signing key", "gw/1")]
    assert told(70 * DAY) == []
    assert told(77 * DAY) == both
    assert told(80 * DAY) == []  # said already
    assert told(89 * DAY + timedelta(hours=2)) == both
    assert told(91 * DAY) == []
    first = next(b for b in (r.json for r in receiver.requests) if b["key"]["name"] == "nightly")
    assert first["key"]["of"] == "admin@agentrel.local" and first["url"].endswith("/settings?tab=keys")
    assert made["key"] not in str(first)
    titles = {d["title"] for d in api.get("/alert-deliveries")["items"]}
    assert any(t.startswith("API key nightly ends on ") for t in titles)
    # the gateway's page says it as well
    with session_scope() as db:
        now = utcnow()
        db.execute(update(GatewayKey).values(valid_from=now - 80 * DAY, valid_until=now + 5 * DAY))
    assert api.get(f"/gateways/{gw['id']}")["keys"][0]["ends_soon"]


def test_the_sweep_is_scheduled_once_an_hour(api, worker):
    from agentrel_api.core.db import get_engine
    from agentrel_api.workers.runner import schedule_periodic
    from sqlalchemy import text

    schedule_periodic()
    schedule_periodic()
    with get_engine().connect() as c:
        assert c.execute(text("SELECT count(*) FROM jobs WHERE kind = 'keys.sweep'")).scalar() == 1
    worker.drain()
    with get_engine().connect() as c:
        done = c.execute(text("SELECT status FROM jobs WHERE kind = 'keys.sweep'")).scalar()
    assert done not in ("failed", "queued", "dead")
