"""The request size limit holds without a `Content-Length`: a chunked body is counted as it comes,
before any key is checked, and reading stops at the limit."""

import pytest

from tests.conftest import ADMIN

pytestmark = pytest.mark.integration
LIMIT = 5 * 1024 * 1024
CHUNK = b"x" * 65536


def _chunks(total):
    for _ in range(total // len(CHUNK)):
        yield CHUNK


@pytest.mark.parametrize("path", ["/api/v1/auth/sign-in", "/api/v1/traces/otlp", "/api/v1/mcp"])
def test_a_chunked_body_over_the_limit_is_refused(client, path):
    r = client.post(
        path,
        content=_chunks(2 * LIMIT),
        headers={"Authorization": f"Bearer {ADMIN}", "Content-Type": "application/json"},
    )
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "payload_too_large"
    assert r.headers["x-correlation-id"]


def test_the_console_can_read_the_refusal(client):
    r = client.post(
        "/api/v1/auth/sign-in",
        content=_chunks(2 * LIMIT),
        headers={"Origin": "http://localhost:5173", "Content-Type": "application/json"},
    )
    assert r.status_code == 413
    assert r.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_a_declared_length_over_the_limit_is_refused_unread(client):
    r = client.post("/api/v1/auth/sign-in", content=b"x" * (LIMIT + 1))
    assert r.status_code == 413


def test_a_chunked_body_within_the_limit_is_served(client):
    body = b'{"email": "nobody@agentrel.local", "password": "nope"}'
    r = client.post(
        "/api/v1/auth/sign-in",
        content=iter([body[:20], body[20:]]),
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 401
