"""Admins change a member's role and remove members (ADR-0027). Nobody changes themselves, a
removed member's keys, sessions and links stop at once, and a removed person can be invited back."""

import pytest
from agentrel_cli.client import ApiError
from fastapi.testclient import TestClient

from tests.conftest import ADMIN, REVIEWER

REV = "reviewer@agentrel.local"
PASSWORD = "a long enough passphrase"


def _auth(key):
    return {"Authorization": f"Bearer {key}"}


def test_a_new_role_applies_to_the_next_request(api, client):
    assert client.get("/api/v1/me", headers=_auth(REVIEWER)).json()["role"] == "reviewer"
    out = client.patch(
        "/api/v1/members/Reviewer@agentrel.local", json={"role": "viewer"}, headers=_auth(ADMIN)
    )
    assert out.status_code == 200 and out.json()["role"] == "viewer"
    assert client.get("/api/v1/me", headers=_auth(REVIEWER)).json()["role"] == "viewer"
    # a viewer cannot do what the reviewer could
    agent = {"slug": "role-agent", "name": "r", "risk_level": "low", "agent_type": "conversational"}
    assert client.post("/api/v1/agents", json=agent, headers=_auth(REVIEWER)).status_code == 403
    events = api.get("/audit-events?action=member.role_change")["items"]
    assert events[0]["data"].items() >= {"from": "reviewer", "to": "viewer"}.items()


def test_an_open_password_link_follows_the_new_role(api, client):
    token = api.post(f"/members/{REV}/password-link")["token"]
    client.patch(f"/api/v1/members/{REV}", json={"role": "engineer"}, headers=_auth(ADMIN))
    seen = client.post("/api/v1/auth/access-links/inspect", json={"token": token}).json()
    assert seen["role"] == "engineer"


def test_nobody_changes_or_removes_themselves(client):
    for call in (
        lambda: client.patch(
            "/api/v1/members/admin@agentrel.local", json={"role": "viewer"}, headers=_auth(ADMIN)
        ),
        lambda: client.delete("/api/v1/members/admin@agentrel.local", headers=_auth(ADMIN)),
    ):
        r = call()
        assert r.status_code == 422 and "ask another admin" in r.json()["error"]["message"]


def test_another_admin_can_step_an_admin_down(api, client):
    client.patch(f"/api/v1/members/{REV}", json={"role": "admin"}, headers=_auth(ADMIN))
    r = client.patch(
        "/api/v1/members/admin@agentrel.local", json={"role": "engineer"}, headers=_auth(REVIEWER)
    )
    assert r.status_code == 200
    assert client.get("/api/v1/me", headers=_auth(ADMIN)).json()["role"] == "engineer"


def test_removing_a_member_stops_their_keys_sessions_and_links(api, client):
    # the reviewer has a password, a console session and an open password link
    link = api.post(f"/members/{REV}/password-link")["token"]
    browser = TestClient(client.app)
    assert (
        browser.post(
            "/api/v1/auth/access-links/accept", json={"token": link, "password": PASSWORD}
        ).status_code
        == 200
    )
    pending = api.post(f"/members/{REV}/password-link")["token"]
    assert next(m for m in api.get("/members") if m["email"] == REV)["api_keys"] == 1

    out = client.delete(f"/api/v1/members/{REV}", headers=_auth(ADMIN))
    assert out.status_code == 200 and out.json() == {"ok": True, "keys_revoked": 1, "sessions_ended": 1}

    assert REV not in [m["email"] for m in api.get("/members")]
    assert client.get("/api/v1/me", headers=_auth(REVIEWER)).status_code == 401
    assert browser.get("/api/v1/me").status_code == 401
    assert client.post("/api/v1/auth/access-links/inspect", json={"token": pending}).status_code == 404
    signed = client.post("/api/v1/auth/sign-in", json={"email": REV, "password": PASSWORD})
    assert signed.status_code == 401
    event = api.get("/audit-events?action=member.remove")["items"][0]
    assert (
        event["data"].items()
        >= {"email": REV, "role": "reviewer", "keys_revoked": 1, "sessions_ended": 1}.items()
    )
    browser.close()


def test_a_removed_person_can_be_invited_back_and_starts_from_nothing(api, client):
    client.delete(f"/api/v1/members/{REV}", headers=_auth(ADMIN))
    token = api.post("/members/invites", {"email": REV, "role": "viewer"})["token"]
    r = client.post(
        "/api/v1/auth/access-links/accept", json={"token": token, "password": PASSWORD, "name": "Rev"}
    )
    assert r.status_code == 200 and r.json()["role"] == "viewer"
    back = next(m for m in api.get("/members") if m["email"] == REV)
    assert back == {"email": REV, "name": "Rev", "role": "viewer", "has_password": True, "api_keys": 0}
    assert client.get("/api/v1/me", headers=_auth(REVIEWER)).status_code == 401  # the old key stays revoked


def test_only_admins_manage_members(reviewer_api):
    with pytest.raises(ApiError, match="403"):
        reviewer_api.request("PATCH", "/members/admin@agentrel.local", json={"role": "viewer"})
    with pytest.raises(ApiError, match="403"):
        reviewer_api.request("DELETE", "/members/admin@agentrel.local")


def test_unknown_members_and_roles_are_refused(client):
    assert client.delete("/api/v1/members/nobody@agentrel.local", headers=_auth(ADMIN)).status_code == 404
    r = client.patch(f"/api/v1/members/{REV}", json={"role": "owner"}, headers=_auth(ADMIN))
    assert r.status_code == 422
