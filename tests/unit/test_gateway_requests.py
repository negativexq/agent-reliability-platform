"""Who has no credential makes the gateway read nothing, and who has one cannot send it more than
`max_request_bytes`: the API and the model proxy have had such a limit, the gateway did not."""

import json

import httpx
import pytest
from agentrel_gateway.app import create_app

from tests.unit.test_gateway import AUTH, env, make, receipts, reset, run  # noqa: F401 - fixture

JSON = {"Content-Type": "application/json"}


def _client(gw):
    transport = httpx.ASGITransport(app=create_app(gw, background=False))
    return httpx.AsyncClient(transport=transport, base_url="http://gw")


def _body(size, read):
    async def chunks():  # no Content-Length: the size is known only by reading
        yield b'{"arguments": {"note": "'
        for _ in range(size // 1000):
            read.append(1000)
            yield b"a" * 1000
        yield b'"}}'

    return chunks()


@run
@pytest.mark.parametrize("path", ["/tools/get_order", "/sessions/s/close", "/mcp"])
async def test_nothing_is_read_for_a_request_without_a_credential(env, path):  # noqa: F811
    gw, backend = make(env)
    read: list[int] = []
    async with _client(gw) as c:
        for headers in ({}, {"Authorization": "Bearer agent-somebody-else-000000000000"}):
            r = await c.post(path, content=_body(50_000, read), headers=headers | JSON)
            assert r.status_code == 401 and r.json()["error"]["code"] == "unauthenticated"
        assert (await c.post(path, content=b"{no json", headers=JSON)).status_code == 401
    assert read == [] and backend.requests == [] and receipts(gw) == []


@run
@pytest.mark.parametrize("path", ["/tools/get_session", "/mcp"])
async def test_a_body_over_the_limit_is_refused_and_not_read_to_the_end(env, path):  # noqa: F811
    gw, backend = make(env, max_request_bytes=20_000)
    headers = {**AUTH, **JSON, "X-Session-Id": "s", "Accept": "application/json, text/event-stream"}
    read: list[int] = []
    async with _client(gw) as c:
        assert (await c.post(path, content=_body(500_000, read), headers=headers)).status_code == 413
        assert sum(read) <= 22_000
        whole = json.dumps({"arguments": {"note": "a" * 30_000}}).encode()
        assert (await c.post(path, content=whole, headers=headers)).status_code == 413
    assert backend.requests == [] and receipts(gw) == []


@run
async def test_a_body_under_the_limit_is_served(env):  # noqa: F811
    gw, _ = make(env, max_request_bytes=20_000)
    await reset("gw-size")
    headers = {**AUTH, "X-Session-Id": "gw-size", "X-Sandbox-Id": "gw-size"}
    async with _client(gw) as c:
        r = await c.post("/tools/get_session", json={"arguments": {}}, headers=headers)
        assert r.status_code == 200
        r = await c.post("/tools/get_session", content=b"{no json", headers=headers | JSON)
        assert r.status_code == 422
        assert (await c.post("/sessions/gw-size/close", headers=headers)).json()["calls"] == 1
        assert "CallBody" in (await c.get("/openapi.json")).text
