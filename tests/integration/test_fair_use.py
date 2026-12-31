"""One key or session cannot take the API from the others (core/fair_use.py)."""

import asyncio

import httpx
import pytest
from agentrel_api.core.config import get_settings
from agentrel_api.core.fair_use import SENT_BY_MACHINES, FairUse
from starlette.responses import PlainTextResponse

from tests.conftest import ADMIN, REVIEWER
from tests.support.waits import soon

pytestmark = pytest.mark.integration


class Slow:
    """An API that answers when it is told to, and knows how much it does at once."""

    def __init__(self):
        self.now: dict[str, int] = {}
        self.most: dict[str, int] = {}
        self.go = asyncio.Event()

    async def __call__(self, scope, receive, send):
        who = dict(scope["headers"]).get(b"authorization", b"nobody").decode()
        self.now[who] = self.now.get(who, 0) + 1
        self.most[who] = max(self.most.get(who, 0), self.now[who])
        try:
            if who.endswith("breaks"):
                raise RuntimeError("the handler broke")
            await soon(self.go.wait())
            await PlainTextResponse("ok", 401 if who.endswith("made-up") else 200)(scope, receive, send)
        finally:
            self.now[who] -= 1


@pytest.fixture
def limits(monkeypatch):
    def _set(**kw):
        for k, v in kw.items():
            monkeypatch.setattr(get_settings(), f"api_{k}", v)

    return _set


def _http(app):
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://api/api/v1")


def _as(key):
    return {"Authorization": f"Bearer {key}"}


async def _settle():
    for _ in range(50):
        await asyncio.sleep(0)


def test_a_busy_key_waits_for_its_own_turn_and_nobody_else_does(limits):
    limits(concurrent_requests=3)

    async def go():
        api = Slow()
        fair = FairUse(api)
        async with _http(fair) as c:
            busy = [asyncio.create_task(c.get("/traces", headers=_as("busy"))) for _ in range(20)]
            await _settle()
            other = asyncio.create_task(c.get("/traces", headers=_as("other")))
            await _settle()
            assert api.now == {"Bearer busy": 3, "Bearer other": 1}
            api.go.set()
            assert {r.status_code for r in await asyncio.gather(other, *busy)} == {200}  # late, not refused
            assert api.most["Bearer busy"] == 3
            for _ in range(5):  # one that breaks gives its turn back
                assert (await c.get("/traces", headers=_as("breaks"))).status_code == 500
        assert fair.turns == {}

    asyncio.run(go())


def test_a_queue_has_an_end(limits, monkeypatch):
    limits(concurrent_requests=1)
    monkeypatch.setattr("agentrel_api.core.fair_use.WAITING", 2)
    monkeypatch.setattr("agentrel_api.core.fair_use.PATIENCE_S", 0.05)

    async def go():
        api = Slow()
        fair = FairUse(api)
        async with _http(fair) as c:
            asked = [asyncio.create_task(c.get("/traces", headers=_as("k"))) for _ in range(3)]
            await _settle()
            r = await c.get("/traces", headers=_as("k"))  # one works, two wait: no room
            assert r.status_code == 503 and r.headers["Retry-After"] == "1"
            await asyncio.wait(asked, timeout=1, return_when=asyncio.FIRST_COMPLETED)
            await asyncio.sleep(0.1)
            assert sorted(t.done() for t in asked) == [False, True, True]  # and the two gave up
            api.go.set()
            assert sorted([(await t).status_code for t in asked]) == [200, 503, 503]
        assert fair.turns == {}

    asyncio.run(go())


def test_the_limit_per_minute_is_for_each_caller_and_not_for_what_agents_send(limits):
    limits(requests_per_minute=5, concurrent_requests=0)

    async def go():
        api = Slow()
        api.go.set()
        fair = FairUse(api)
        async with _http(fair) as c:

            async def many(n, method="GET", path="/traces", **headers):
                return [(await c.request(method, path, headers=headers)).status_code for _ in range(n)]

            assert await many(7, **_as("a")) == [200] * 5 + [429] * 2
            assert await many(2, **{"Authorization": "bearer   a"}) == [429] * 2  # the same key
            assert await many(5, **_as("b")) == [200] * 5
            session = {"Cookie": "x=1; agentrel_session=s1"}
            assert await many(6, **session) == [200] * 5 + [429]
            assert await many(1, **{"Cookie": "agentrel_session=s2"}) == [200]
            assert await many(9) == [200] * 9  # without a credential: refused by the API itself
            for path in (
                "/traces/ingest",
                "/traces/otlp",
                "/otlp/v1/traces",
                "/tool-receipts",
                "/model-requests",
            ):
                assert await many(6, "POST", path, **_as("a")) == [200] * 6
            assert await many(9, "POST", "/mcp", **_as("a")) == [200] * 9  # it has its own
            assert await many(1, "GET", "/traces/ingest", **_as("a")) == [429]
            assert await many(9, **_as("made-up")) == [401] * 9
        assert len(fair.rate.hits) == 4  # a, b, s1, s2: no memory for keys that do not exist

    asyncio.run(go())


def test_the_paths_that_are_not_counted_exist(client):
    for path in SENT_BY_MACHINES:
        assert client.post(path, json={}, headers=_as(ADMIN)).status_code not in (404, 405), path


def test_the_api_says_when_to_come_back_and_the_cli_does(client, api, limits, monkeypatch):
    limits(requests_per_minute=3)
    for _ in range(3):
        assert client.get("/api/v1/me", headers=_as(ADMIN)).status_code == 200
    r = client.get("/api/v1/me", headers={**_as(ADMIN), "Origin": "http://localhost:5173"})
    assert r.status_code == 429 and 1 <= int(r.headers["Retry-After"]) <= 60
    assert r.json()["error"]["code"] == "rate_limited" and r.headers["access-control-allow-origin"]
    assert client.get("/api/v1/me", headers=_as(REVIEWER)).status_code == 200

    waited = []

    def sleep(s):
        waited.append(s)
        limits(requests_per_minute=0)

    monkeypatch.setattr("agentrel_cli.client.time.sleep", sleep)
    assert api.get("/me")["email"] and len(waited) == 1


def test_mcp_tools_work_while_their_key_may_do_one_thing_at_once(client, limits):
    """A tool calls the API for its answer: an MCP request that held the only turn would wait for itself."""
    limits(concurrent_requests=1)
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "list_agents", "arguments": {}},
    }
    headers = {**_as(ADMIN), "Accept": "application/json, text/event-stream"}
    r = client.post("/api/v1/mcp", json=body, headers=headers)
    assert r.status_code == 200 and not r.json()["result"].get("isError"), r.text
