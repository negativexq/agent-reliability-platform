"""Console sign-in (ADR-0026): a session in an HttpOnly cookie, never a credential the console
could read. Password or API key in, cookie out; sign-out, timeouts and revoked keys end it."""

from datetime import timedelta

import pytest
from agentrel_api.core.db import utcnow
from agentrel_api.models import ApiKey, ConsoleSession
from agentrel_api.modules.identity import router as identity
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from tests.conftest import ADMIN

ADMIN_EMAIL = "admin@agentrel.local"
PASSWORD = "test-admin-password"
CONSOLE = "http://localhost:5173"  # the default AGENTREL_CORS_ORIGINS


@pytest.fixture
def sql(db):
    from agentrel_api.core.db import get_engine

    with Session(get_engine()) as s:
        yield s


def sign_in(client, email=ADMIN_EMAIL, password=PASSWORD, **headers):
    return client.post("/api/v1/auth/sign-in", json={"email": email, "password": password}, headers=headers)


def set_cookie(r) -> str:
    return r.headers["set-cookie"]


def test_sign_in_sets_an_httponly_session_cookie_and_returns_no_credential(client):
    r = sign_in(client, email="Admin@AgentRel.local")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["email"] == ADMIN_EMAIL and body["role"] == "admin"
    assert body["session"]["via"] == "password"
    assert "key" not in body and "token" not in body
    cookie = set_cookie(r).lower()
    assert cookie.startswith("agentrel_session=")
    for attribute in ("httponly", "samesite=strict", "path=/api", "max-age=43200"):
        assert attribute in cookie
    assert "secure" not in cookie  # plain http here; over https the cookie is Secure

    me = client.get("/api/v1/me")  # the client sends the cookie back, no Authorization header
    assert me.status_code == 200
    assert me.json()["email"] == ADMIN_EMAIL
    assert me.json()["session"]["via"] == "password"
    assert me.json()["api_key_id"] is None


def test_sign_out_ends_the_session_and_clears_the_cookie(client):
    sign_in(client)
    token = client.cookies.get("agentrel_session")
    out = client.post("/api/v1/auth/sign-out", headers={"Origin": CONSOLE})
    assert out.json() == {"ok": True, "revoked": True}
    assert 'agentrel_session=""' in set_cookie(out) and "max-age=0" in set_cookie(out).lower()
    client.cookies.clear()
    client.cookies.set("agentrel_session", token)  # a copy of the cookie kept by an attacker
    assert client.get("/api/v1/me").status_code == 401


def test_sign_out_with_an_api_key_revokes_nothing(api):
    assert api.post("/auth/sign-out") == {"ok": True, "revoked": False}
    assert api.get("/me")["role"] == "admin"


def test_a_change_with_the_cookie_must_come_from_the_console(client):
    sign_in(client)
    body = {"name": "from a session"}
    assert client.post("/api/v1/api-keys", json=body).status_code == 403  # no Origin
    foreign = client.post("/api/v1/api-keys", json=body, headers={"Origin": "http://localhost:3000"})
    assert foreign.status_code == 403
    assert "console" in foreign.json()["error"]["message"]
    ok = client.post("/api/v1/api-keys", json=body, headers={"Origin": CONSOLE})
    assert ok.status_code == 201, ok.text
    # served from the API's own origin (a reverse proxy in front of both)
    same = client.post("/api/v1/api-keys", json=body, headers={"Origin": "http://testserver"})
    assert same.status_code == 201
    assert client.get("/api/v1/me").status_code == 200  # reads need no Origin


def test_another_site_cannot_sign_a_browser_in(client):
    r = sign_in(client, Origin="https://evil.example")
    assert r.status_code == 403
    assert "set-cookie" not in r.headers
    assert sign_in(client, Origin=CONSOLE).status_code == 200


def test_an_api_key_opens_a_session_without_the_console_keeping_the_key(client):
    r = client.post("/api/v1/auth/session", headers={"Authorization": f"Bearer {ADMIN}", "Origin": CONSOLE})
    assert r.status_code == 200, r.text
    assert r.json()["session"]["via"] == "api_key"
    assert "agentrel_session=" in set_cookie(r)
    me = client.get("/api/v1/me").json()
    assert me["session"]["via"] == "api_key" and me["api_key_id"] is not None
    # a session cannot open another session
    again = client.post("/api/v1/auth/session", headers={"Origin": CONSOLE})
    assert again.status_code == 422


def test_revoking_the_key_ends_the_sessions_opened_with_it(client, api):
    created = api.post("/api-keys", {"name": "laptop"})
    r = client.post("/api/v1/auth/session", headers={"Authorization": f"Bearer {created['key']}"})
    assert r.status_code == 200
    assert client.get("/api/v1/me").status_code == 200
    revoke = client.delete(f"/api/v1/api-keys/{created['id']}", headers={"Authorization": f"Bearer {ADMIN}"})
    assert revoke.status_code == 200
    assert client.get("/api/v1/me").status_code == 401


def test_telemetry_keys_cannot_open_a_session(client, api):
    agent = {"slug": "sess-agent", "name": "s", "risk_level": "low", "agent_type": "conversational"}
    api.post("/agents", agent)
    key = api.post("/api-keys", {"name": "exporter", "telemetry_agent": "sess-agent"})
    r = client.post("/api/v1/auth/session", headers={"Authorization": f"Bearer {key['key']}"})
    assert r.status_code == 403
    assert "set-cookie" not in r.headers


@pytest.mark.parametrize(
    "change",
    [
        {"last_seen_at": utcnow() - timedelta(minutes=121)},  # idle past the 2 h timeout
        {"expires_at": utcnow() - timedelta(seconds=1)},  # past the 12 h lifetime
    ],
    ids=["idle", "expired"],
)
def test_a_session_ends_when_idle_or_past_its_lifetime(client, sql, change):
    sign_in(client)
    assert client.get("/api/v1/me").status_code == 200
    sql.execute(update(ConsoleSession).values(**change))
    sql.commit()
    r = client.get("/api/v1/me")
    assert r.status_code == 401
    assert "sign in again" in r.json()["error"]["message"]


def test_use_keeps_a_session_alive(client, sql):
    sign_in(client)
    sql.execute(update(ConsoleSession).values(last_seen_at=utcnow() - timedelta(minutes=100)))
    sql.commit()
    assert client.get("/api/v1/me").status_code == 200
    seen = sql.scalar(select(ConsoleSession.last_seen_at))
    assert utcnow() - seen < timedelta(minutes=1)


def test_the_role_is_read_on_every_request(client, sql):
    from agentrel_api.models import Membership

    sign_in(client)
    sql.execute(update(Membership).values(role="viewer"))
    sql.commit()
    assert client.get("/api/v1/me").json()["role"] == "viewer"


def test_old_sessions_are_deleted_at_the_next_sign_in(client, sql):
    sign_in(client)
    sql.execute(update(ConsoleSession).values(expires_at=utcnow() - timedelta(days=2)))
    sql.commit()
    sign_in(client)
    assert sql.scalar(select(ConsoleSession.id).where(ConsoleSession.expires_at < utcnow())) is None
    assert len(sql.scalars(select(ConsoleSession)).all()) == 1


def test_the_token_is_stored_only_as_a_hash(client, sql):
    sign_in(client)
    token = client.cookies.get("agentrel_session")
    stored = sql.scalar(select(ConsoleSession.token_hash))
    assert stored != token and len(stored) == 64


def test_wrong_password_and_unknown_user_get_the_same_answer(client):
    wrong = sign_in(client, password="nope")
    unknown = sign_in(client, email="nobody@agentrel.local")
    no_password = sign_in(client, email="reviewer@agentrel.local")
    for r in (wrong, unknown, no_password):
        assert r.status_code == 401
        assert r.json()["error"]["message"] == "Wrong email or password."
        assert "set-cookie" not in r.headers


def test_repeated_failures_are_throttled(client):
    identity._failures.clear()
    try:
        for _ in range(identity.MAX_FAILURES):
            assert sign_in(client, password="nope").status_code == 401
        assert sign_in(client).status_code == 429
    finally:
        identity._failures.clear()
    assert sign_in(client).status_code == 200


def test_sign_in_and_out_are_audited(client, api):
    sign_in(client)
    client.post("/api/v1/auth/sign-out", headers={"Origin": CONSOLE})
    client.post("/api/v1/auth/session", headers={"Authorization": f"Bearer {ADMIN}"})
    events = api.get("/audit-events?action=auth.")["items"]
    got = sorted((e["action"], (e.get("data") or {}).get("via")) for e in events)
    assert got == [("auth.sign_in", "api_key"), ("auth.sign_in", "password"), ("auth.sign_out", None)]
    assert {e["actor"] for e in events} == {ADMIN_EMAIL}


def test_no_api_key_is_created_by_signing_in(client, sql):
    before = sql.scalar(select(ApiKey.id).where(ApiKey.name == "console sign-in"))
    sign_in(client)
    assert sql.scalar(select(ApiKey.id).where(ApiKey.name == "console sign-in")) == before
