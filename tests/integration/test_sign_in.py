"""Console sign-in (ADR-0026): a session in an HttpOnly cookie, never a credential the console
could read. Password or API key in, cookie out; sign-out, timeouts and revoked keys end it."""

import time
from datetime import timedelta

import pytest
from agentrel_api.core.db import utcnow
from agentrel_api.models import ApiKey, ConsoleSession, SignInFailures
from agentrel_api.modules.identity import router as identity
from agentrel_api.modules.identity import throttle
from agentrel_cli.client import ApiError
from sqlalchemy import func, select, update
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
    created = api.post("/api-keys", {"name": "laptop", "use": "full"})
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


# ------------------------------------------------------------------ guessing (identity/throttle.py)


def browser(address, trusted=()):
    """A client at an address, through uvicorn's own handling of proxies as the server runs it."""
    from agentrel_api.main import app
    from fastapi.testclient import TestClient
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    return TestClient(ProxyHeadersMiddleware(app, trusted_hosts=list(trusted)), client=(address, 5000))


def test_repeated_failures_are_throttled(client, sql):
    for _ in range(throttle.PER_EMAIL):
        assert sign_in(client, password="nope").status_code == 401
    r = sign_in(client)  # also with the right password: whoever guesses must not learn that it was right
    assert r.status_code == 429
    assert "this email. Try again in 10 minutes." in r.json()["error"]["message"]
    assert 590 <= r.json()["error"]["details"]["retry_after_s"] <= 600
    assert sign_in(client, email="someone@example.test").status_code == 401  # others are not held up

    # trying meanwhile does not make it longer, and it is over when the window is
    sql.execute(update(SignInFailures).values(started_at=func.now() - throttle.WINDOW))
    sql.commit()
    assert sign_in(client).status_code == 200
    assert sign_in(client, password="nope").status_code == 401  # and starts at one


def test_a_right_password_starts_over(client):
    for _ in range(3):
        for _ in range(throttle.PER_EMAIL - 1):
            assert sign_in(client, password="nope").status_code == 401
        assert sign_in(client).status_code == 200


def test_the_count_is_every_replicas_and_survives_a_restart(client, sql):
    """The count is in the database and not in the process."""
    for i in range(throttle.PER_EMAIL):
        with browser(f"203.0.113.{i}") as replica:
            assert sign_in(replica, password="nope").status_code == 401
    assert sign_in(client).status_code == 429
    kept = sql.scalars(select(SignInFailures.key)).all()
    assert all(len(k) == 64 for k in kept)  # hashes, no email and no address


def test_guesses_sent_at_once_are_all_counted(client, monkeypatch):
    """Counted when it was wrong, all of them would have been let in before the first one was."""
    from concurrent.futures import ThreadPoolExecutor

    looked = []
    monkeypatch.setattr(identity, "verify_password", lambda *a: looked.append(time.sleep(0.2)))
    with ThreadPoolExecutor(30) as pool:
        codes = list(pool.map(lambda _: sign_in(client, password="nope").status_code, range(30)))
    assert len(looked) == throttle.PER_EMAIL
    assert sorted(codes) == [401] * throttle.PER_EMAIL + [429] * (30 - throttle.PER_EMAIL)


def test_one_address_cannot_guess_at_many_accounts(client, monkeypatch, sql):
    monkeypatch.setattr(throttle, "PER_ADDRESS", 5)
    with browser("203.0.113.7") as c, browser("203.0.113.8") as other:
        for i in range(5):
            assert sign_in(c, email=f"nobody-{i}@example.test").status_code == 401
            assert sign_in(other).status_code == 200  # a right password is not counted
        r = sign_in(c)
        assert r.status_code == 429 and "your network address" in r.json()["error"]["message"]
        n = len(sql.scalars(select(SignInFailures.key)).all())
        assert sign_in(c, email="one-more@example.test").status_code == 429
        sql.rollback()
        assert len(sql.scalars(select(SignInFailures.key)).all()) == n  # a refused address adds no rows
        assert sign_in(other).status_code == 200


def test_ipv6_counts_by_network(client, monkeypatch):
    monkeypatch.setattr(throttle, "PER_ADDRESS", 2)
    for host in ("2001:db8:1:2::1", "2001:db8:1:2:ffff::9"):
        with browser(host) as c:
            assert sign_in(c, email=f"{host[-1]}@example.test").status_code == 401
    with browser("2001:db8:1:2::3") as c:
        assert sign_in(c).status_code == 429
    with browser("2001:db8:1:3::3") as c:
        assert sign_in(c).status_code == 200


def test_behind_a_proxy_the_clients_own_address_counts(client, monkeypatch, caplog):
    monkeypatch.setattr(throttle, "PER_ADDRESS", 2)
    proxy = "10.0.0.2"
    with browser(proxy, trusted=[proxy]) as c:
        for i in range(2):  # what a client puts in the header itself is not believed
            via = {"X-Forwarded-For": f"198.51.100.{i}, 203.0.113.7"}
            assert sign_in(c, email=f"n{i}@example.test", **via).status_code == 401
        assert sign_in(c, **{"X-Forwarded-For": "198.51.100.9, 203.0.113.7"}).status_code == 429
        assert sign_in(c, **{"X-Forwarded-For": "203.0.113.8"}).status_code == 200
    # a proxy nobody named: its address is everybody's, so it does not count, and that is logged
    with browser(proxy) as c:
        for i in range(4):
            via = {"X-Forwarded-For": "203.0.113.7"}
            assert sign_in(c, email=f"m{i}@example.test", **via).status_code == 401
        assert sign_in(c, **{"X-Forwarded-For": "203.0.113.7"}).status_code == 200
    assert "FORWARDED_ALLOW_IPS" in caplog.text


def test_counts_whose_window_is_over_are_deleted(client, sql):
    from agentrel_api.workers.runner import handle_job_sweep

    for i in range(3):
        sign_in(client, email=f"nobody-{i}@example.test")
    old = sql.scalars(select(SignInFailures.key).limit(2)).all()
    ended = func.now() - throttle.WINDOW  # the clock that is asked, which can be behind this one
    sql.execute(update(SignInFailures).where(SignInFailures.key.in_(old)).values(started_at=ended))
    sql.commit()
    handle_job_sweep(None)
    assert len(sql.scalars(select(SignInFailures.key)).all()) == 1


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


# ------------------------------------------------------------------ a person's own sessions


def _browser(client_factory, ua):
    """A second browser: its own cookie jar and User-Agent."""
    c = client_factory()
    c.headers["User-Agent"] = ua
    assert sign_in(c).status_code == 200
    return c


@pytest.fixture
def new_client(db):
    from agentrel_api.main import app
    from fastapi.testclient import TestClient

    opened = []

    def make():
        c = TestClient(app)
        opened.append(c)
        return c

    yield make
    for c in opened:
        c.close()


def test_a_person_lists_their_sessions_and_sees_which_is_this_one(new_client, api):
    laptop = _browser(new_client, "Mozilla/5.0 (Macintosh) Firefox/140.0")
    _browser(new_client, "Mozilla/5.0 (iPhone) Safari/604.1")
    api.post("/auth/session")  # an API key's session: listed with how it was opened
    rows = laptop.get("/api/v1/auth/sessions").json()
    assert len(rows) == 3
    assert [r["current"] for r in rows].count(True) == 1
    mine = next(r for r in rows if r["current"])
    assert "Firefox" in mine["user_agent"] and mine["via"] == "password"
    assert sorted(r["via"] for r in rows) == ["api_key", "password", "password"]
    assert all("token" not in r and "token_hash" not in r for r in rows)


def test_signing_out_everywhere_else_keeps_this_browser(new_client):
    laptop = _browser(new_client, "laptop")
    phone = _browser(new_client, "phone")
    r = laptop.post("/api/v1/auth/sessions/revoke-others", headers={"Origin": CONSOLE})
    assert r.json() == {"ok": True, "revoked": 1}
    assert phone.get("/api/v1/me").status_code == 401
    assert laptop.get("/api/v1/me").status_code == 200
    assert [s["current"] for s in laptop.get("/api/v1/auth/sessions").json()] == [True]


def test_one_session_can_be_ended_from_another(new_client):
    laptop = _browser(new_client, "laptop")
    phone = _browser(new_client, "phone")
    phone_id = next(s["id"] for s in laptop.get("/api/v1/auth/sessions").json() if not s["current"])
    assert laptop.delete(f"/api/v1/auth/sessions/{phone_id}", headers={"Origin": CONSOLE}).status_code == 200
    assert phone.get("/api/v1/me").status_code == 401
    assert laptop.get("/api/v1/me").status_code == 200


def test_ending_the_current_session_signs_out(new_client):
    laptop = _browser(new_client, "laptop")
    me = next(s["id"] for s in laptop.get("/api/v1/auth/sessions").json())
    r = laptop.delete(f"/api/v1/auth/sessions/{me}", headers={"Origin": CONSOLE})
    assert r.status_code == 200 and "max-age=0" in set_cookie(r).lower()
    assert laptop.get("/api/v1/me").status_code == 401


def test_nobody_sees_or_ends_another_persons_sessions(new_client, reviewer_api):
    laptop = _browser(new_client, "laptop")
    mine = laptop.get("/api/v1/auth/sessions").json()[0]["id"]
    assert reviewer_api.get("/auth/sessions") == []
    from agentrel_cli.client import ApiError

    with pytest.raises(ApiError, match="404"):
        reviewer_api.request("DELETE", f"/auth/sessions/{mine}")
    assert reviewer_api.post("/auth/sessions/revoke-others") == {"ok": True, "revoked": 0}
    assert laptop.get("/api/v1/me").status_code == 200


def test_ended_and_expired_sessions_are_not_listed(new_client, sql):
    laptop = _browser(new_client, "laptop")
    _browser(new_client, "phone")
    sql.execute(
        update(ConsoleSession).where(ConsoleSession.user_agent == "phone").values(expires_at=utcnow())
    )
    sql.commit()
    assert [s["user_agent"] for s in laptop.get("/api/v1/auth/sessions").json()] == ["laptop"]


def test_ending_sessions_is_audited(new_client, api):
    laptop = _browser(new_client, "laptop")
    _browser(new_client, "phone")
    _browser(new_client, "tablet")
    phone_id = next(s["id"] for s in laptop.get("/api/v1/auth/sessions").json() if s["user_agent"] == "phone")
    laptop.delete(f"/api/v1/auth/sessions/{phone_id}", headers={"Origin": CONSOLE})
    laptop.post("/api/v1/auth/sessions/revoke-others", headers={"Origin": CONSOLE})
    events = api.get("/audit-events?action=auth.s")["items"]
    got = {e["action"]: e.get("data") for e in events}
    assert got["auth.session_revoke"] == {"session": phone_id}
    assert got["auth.sign_out_everywhere"] == {"sessions": 1}


# ------------------------------------------------------------------ an admin, and somebody else's sessions


def _reviewer_browser(new_client, api, ua):
    token = api.post("/members/reviewer@agentrel.local/password-link")["token"]
    c = new_client()
    c.headers["User-Agent"] = ua
    body = {"token": token, "password": "a long enough passphrase"}
    r = c.post("/api/v1/auth/access-links/accept", json=body, headers={"Origin": CONSOLE})
    assert r.status_code == 200, r.text
    return c


def test_an_admin_ends_a_members_sessions(new_client, api, reviewer_api):
    path = "/members/Reviewer@agentrel.local/sessions"
    lost = _reviewer_browser(new_client, api, "lost laptop")
    desk = new_client()
    desk.headers["User-Agent"] = "desk"
    body = {"email": "reviewer@agentrel.local", "password": "a long enough passphrase"}
    assert desk.post("/api/v1/auth/sign-in", json=body, headers={"Origin": CONSOLE}).status_code == 200

    seen = api.get(path)
    assert [s["user_agent"] for s in seen] == ["desk", "lost laptop"] and not any(s["current"] for s in seen)
    assert all("token" not in k for s in seen for k in s)
    gone = seen[1]["id"]
    assert api.request("DELETE", f"{path}?session_id={gone}") == {"ok": True, "revoked": 1}
    assert lost.get("/api/v1/me").status_code == 401 and desk.get("/api/v1/me").status_code == 200
    with pytest.raises(ApiError, match="404"):  # it has ended already
        api.request("DELETE", f"{path}?session_id={gone}")
    assert api.request("DELETE", path)["revoked"] == 1 and api.request("DELETE", path)["revoked"] == 0
    assert desk.get("/api/v1/me").status_code == 401 and api.get(path) == []
    assert reviewer_api.get("/me")["email"]  # keys are another matter

    events = api.get("/audit-events?action=member.sessions_end")["items"]
    assert [e["data"]["sessions"] for e in events] == [[seen[0]["id"]], [gone]]


def test_who_may_see_and_end_a_members_sessions(new_client, api, reviewer_api, sql):
    laptop = _browser(new_client, "laptop")
    mine, admins = (
        laptop.get("/api/v1/auth/sessions").json()[0]["id"],
        "/members/admin@agentrel.local/sessions",
    )
    for method in ("GET", "DELETE"):
        with pytest.raises(ApiError, match="403"):
            reviewer_api.request(method, admins)
        with pytest.raises(ApiError, match="404"):
            api.request(method, "/members/nobody@agentrel.local/sessions")
    with pytest.raises(ApiError, match="Settings, Account"):
        api.request("DELETE", admins)
    with pytest.raises(ApiError, match="404"):  # a session of somebody else than the path says
        api.request("DELETE", f"/members/reviewer@agentrel.local/sessions?session_id={mine}")
    key = api.post("/api-keys", {"name": "tools", "use": "api"})["key"]
    r = laptop.get(f"/api/v1{admins}", headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 403  # a key for tools does not decide who is in
    assert laptop.get("/api/v1/me").status_code == 200
