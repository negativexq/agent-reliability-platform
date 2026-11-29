"""Console sign-in: email and password exchanged for a revocable API key."""

from agentrel_api.modules.identity import router as identity

ADMIN_EMAIL = "admin@agentrel.local"
PASSWORD = "test-admin-password"


def sign_in(client, email=ADMIN_EMAIL, password=PASSWORD):
    return client.post("/api/v1/auth/sign-in", json={"email": email, "password": password})


def test_sign_in_issues_a_key_that_sign_out_revokes(client):
    r = sign_in(client, email="Admin@AgentRel.local")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["email"] == ADMIN_EMAIL and body["role"] == "admin"
    auth = {"Authorization": f"Bearer {body['key']}"}
    assert client.get("/api/v1/me", headers=auth).json()["email"] == ADMIN_EMAIL

    out = client.post("/api/v1/auth/sign-out", headers=auth)
    assert out.json() == {"ok": True, "revoked": True}
    assert client.get("/api/v1/me", headers=auth).status_code == 401


def test_sign_out_leaves_ordinary_api_keys_alone(api):
    assert api.post("/auth/sign-out") == {"ok": True, "revoked": False}
    assert api.get("/me")["role"] == "admin"


def test_wrong_password_and_unknown_user_get_the_same_answer(client):
    wrong = sign_in(client, password="nope")
    unknown = sign_in(client, email="nobody@agentrel.local")
    no_password = sign_in(client, email="reviewer@agentrel.local")
    for r in (wrong, unknown, no_password):
        assert r.status_code == 401
        assert r.json()["error"]["message"] == "Wrong email or password."


def test_repeated_failures_are_throttled(client):
    identity._failures.clear()
    try:
        for _ in range(identity.MAX_FAILURES):
            assert sign_in(client, password="nope").status_code == 401
        assert sign_in(client).status_code == 429
    finally:
        identity._failures.clear()
    assert sign_in(client).status_code == 200


def test_sign_in_is_audited(client, api):
    sign_in(client)
    events = api.get("/audit-events?action=auth.")["items"]
    assert [e["action"] for e in events] == ["auth.sign_in"]
    assert events[0]["actor"] == ADMIN_EMAIL
