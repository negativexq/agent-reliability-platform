"""Bringing people in: an admin invites someone or hands a member a password link; the person
opens it, chooses a password and is signed in. Links are single-use, expire, and are stored hashed."""

from datetime import timedelta

import pytest
from agentrel_api.core.db import utcnow
from agentrel_api.models import AccessLink
from agentrel_cli.client import ApiError
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from tests.conftest import ADMIN

NEW = "new.person@agentrel.local"
STRONG = "a long enough passphrase"


@pytest.fixture
def sql(db):
    from agentrel_api.core.db import get_engine

    with Session(get_engine()) as s:
        yield s


def accept(client, token, password=STRONG, **extra):
    return client.post(
        "/api/v1/auth/access-links/accept", json={"token": token, "password": password, **extra}
    )


def test_an_invited_person_joins_with_the_role_and_is_signed_in(api, client):
    link = api.post(
        "/members/invites", {"email": "New.Person@AgentRel.local", "name": "Nur", "role": "reviewer"}
    )
    assert link["email"] == NEW and link["role"] == "reviewer" and link["token"]
    # pending: no member yet, so no access before the person accepts
    assert NEW not in [m["email"] for m in api.get("/members")]

    seen = client.post("/api/v1/auth/access-links/inspect", json={"token": link["token"]}).json()
    assert seen == {
        "purpose": "invite",
        "email": NEW,
        "name": "Nur",
        "role": "reviewer",
        "workspace": seen["workspace"],
        "expires_at": seen["expires_at"],
    }

    r = accept(client, link["token"])
    assert r.status_code == 200, r.text
    assert r.json()["role"] == "reviewer" and "agentrel_session=" in r.headers["set-cookie"]
    assert client.get("/api/v1/me").json()["email"] == NEW  # signed in by the cookie
    member = next(m for m in api.get("/members") if m["email"] == NEW)
    assert member == {"email": NEW, "name": "Nur", "role": "reviewer", "has_password": True, "api_keys": 0}

    client.cookies.clear()  # and the password works from now on
    signed = client.post("/api/v1/auth/sign-in", json={"email": NEW, "password": STRONG})
    assert signed.status_code == 200


def test_a_link_works_once(api, client):
    token = api.post("/members/invites", {"email": NEW})["token"]
    assert accept(client, token).status_code == 200
    again = accept(client, token, password="another long passphrase")
    assert again.status_code == 404 and "Ask an admin" in again.json()["error"]["message"]
    assert client.post("/api/v1/auth/access-links/inspect", json={"token": token}).status_code == 404


def test_expired_and_withdrawn_links_do_not_work(api, client, sql):
    old = api.post("/members/invites", {"email": NEW})
    sql.execute(
        update(AccessLink)
        .where(AccessLink.id == old["id"])
        .values(expires_at=utcnow() - timedelta(seconds=1))
    )
    sql.commit()
    assert accept(client, old["token"]).status_code == 404

    withdrawn = api.post("/members/invites", {"email": "other@agentrel.local"})
    out = client.delete(
        f"/api/v1/members/invites/{withdrawn['id']}", headers={"Authorization": f"Bearer {ADMIN}"}
    )
    assert out.status_code == 200
    assert accept(client, withdrawn["token"]).status_code == 404
    assert [link["email"] for link in api.get("/members/invites")] == []


def test_a_new_link_replaces_the_last_one(api, client):
    first = api.post("/members/invites", {"email": NEW})["token"]
    second = api.post("/members/invites", {"email": NEW, "role": "viewer"})["token"]
    assert accept(client, first).status_code == 404
    assert accept(client, second).json()["role"] == "viewer"
    assert len(api.get("/members/invites")) == 0


def test_pending_links_are_listed_without_their_tokens(api):
    api.post("/members/invites", {"email": NEW, "role": "viewer"})
    api.post("/members/reviewer@agentrel.local/password-link")
    rows = api.get("/members/invites")
    assert sorted((r["purpose"], r["email"]) for r in rows) == [
        ("invite", NEW),
        ("password", "reviewer@agentrel.local"),
    ]
    assert all("token" not in r for r in rows)
    assert {r["created_by"] for r in rows} == {"admin@agentrel.local"}


def test_the_token_is_stored_only_as_a_hash(api, sql):
    token = api.post("/members/invites", {"email": NEW})["token"]
    stored = sql.scalar(select(AccessLink.token_hash))
    assert stored != token and len(stored) == 64


def test_a_password_link_lets_a_member_without_one_sign_in(api, client):
    # the seeded reviewer has only an API key
    assert next(m for m in api.get("/members") if m["role"] == "reviewer")["has_password"] is False
    link = api.post("/members/reviewer@agentrel.local/password-link")
    assert link["purpose"] == "password" and link["role"] == "reviewer"
    assert (
        client.post("/api/v1/auth/access-links/inspect", json={"token": link["token"]}).json()["purpose"]
        == "password"
    )
    assert accept(client, link["token"]).json()["email"] == "reviewer@agentrel.local"
    client.cookies.clear()
    r = client.post("/api/v1/auth/sign-in", json={"email": "reviewer@agentrel.local", "password": STRONG})
    assert r.status_code == 200


def test_a_password_reset_ends_the_members_other_sessions(api, client, new_client):
    elsewhere = new_client()
    assert (
        elsewhere.post(
            "/api/v1/auth/sign-in", json={"email": "admin@agentrel.local", "password": "test-admin-password"}
        ).status_code
        == 200
    )
    token = api.post("/members/admin@agentrel.local/password-link")["token"]
    assert accept(client, token).status_code == 200
    assert elsewhere.get("/api/v1/me").status_code == 401  # the old password's session is over
    assert client.get("/api/v1/me").status_code == 200  # the browser that set it is signed in
    old = new_client().post(
        "/api/v1/auth/sign-in", json={"email": "admin@agentrel.local", "password": "test-admin-password"}
    )
    assert old.status_code == 401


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


def test_only_admins_bring_people_in(reviewer_api):
    for call in (
        lambda: reviewer_api.post("/members/invites", {"email": NEW}),
        lambda: reviewer_api.post("/members/admin@agentrel.local/password-link"),
        lambda: reviewer_api.get("/members/invites"),
    ):
        with pytest.raises(ApiError, match="403"):
            call()


def test_existing_people_are_not_invited_again(api):
    with pytest.raises(ApiError, match="already a member"):
        api.post("/members/invites", {"email": "Reviewer@agentrel.local"})
    with pytest.raises(ApiError, match="404"):
        api.post("/members/nobody@agentrel.local/password-link")


@pytest.mark.parametrize(
    ("password", "message"),
    [("short", "at least 12"), (NEW, "not your email")],
    ids=["too-short", "the-email"],
)
def test_weak_passwords_are_refused(api, client, password, message):
    token = api.post("/members/invites", {"email": NEW})["token"]
    r = accept(client, token, password=password)
    assert r.status_code == 422
    assert message in r.text
    assert accept(client, token).status_code == 200  # the link is still usable


def test_another_site_cannot_accept_a_link_for_the_browser(api, client):
    token = api.post("/members/invites", {"email": NEW})["token"]
    r = client.post(
        "/api/v1/auth/access-links/accept",
        json={"token": token, "password": STRONG},
        headers={"Origin": "https://evil.example"},
    )
    assert r.status_code == 403
    assert accept(client, token).status_code == 200  # refused, not used up


def test_bringing_people_in_is_audited(api, client):
    token = api.post("/members/invites", {"email": NEW, "role": "viewer"})["token"]
    accept(client, token)
    api.post("/members/reviewer@agentrel.local/password-link")
    actions = {e["action"]: e for e in api.get("/audit-events?action=member.")["items"]}
    assert actions["member.invite"]["data"].items() >= {"email": NEW, "role": "viewer"}.items()
    assert actions["member.join"]["actor"] == NEW
    assert actions["member.password_link"]["data"].items() >= {"email": "reviewer@agentrel.local"}.items()
