"""Whether an agent can go around its gateway (ADR-0045): what a probe reaches is a real connection here, on
this machine's own address, and the refusals are the demo backend's."""

import asyncio
import json
import socket
import threading

import httpx
import pytest
import uvicorn
from agentrel_gateway import boundary
from agentrel_gateway.app import create_app
from agentrel_gateway.config import ConfigError, load_config
from agentrel_guardrails import receipts as rc

from tests.unit.test_gateway import AGENT_KEY, CONFIG, _pub, env, make, reset, run, tools  # noqa: F401

PROBE = "probe-token-0123456789"
NOTHING = {"order_id": "ORD-none", "amount": 1.0, "currency": "TRY", "idempotency_key": "boundary-test"}
SANDBOX = {"X-Sandbox-Id": "gw-bound"}
NO_MCP = {"mcp_servers": {}, "tool_definitions": None, "facts": {}}
REFUND = {"arguments": NOTHING, "headers": SANDBOX, "session": "gw-bound"}


@pytest.fixture
def listening():
    """A port that takes connections, at an address another machine could have."""
    with socket.create_server(("0.0.0.0", 0), backlog=50) as s:  # noqa: S104
        yield s.getsockname()[1]


@pytest.fixture
def elsewhere(monkeypatch):
    """Names on the gateway's network, which the check takes for another machine."""
    real = socket.getaddrinfo

    def here(host, *a, **kw):
        return real("127.0.0.1" if str(host).endswith(".test") else host, *a, **kw)

    monkeypatch.setattr(socket, "getaddrinfo", here)
    known = {"gone.test": [], "localhost": ["127.0.0.1"]}  # whatever listens on this machine meanwhile
    monkeypatch.setattr(boundary, "_resolved", lambda host: known.get(host, ["192.0.2.7"]))


def with_boundary(env, port, monkeypatch, over=None, **more):  # noqa: F811
    monkeypatch.setenv("CS_PROBE_TOKEN", PROBE)
    b = {"token": "env:CS_PROBE_TOKEN", "refusals": {"execute_refund": REFUND}, **more}
    ups = {"backend": {"url": f"http://backend.test:{port}", "forward_headers": ["X-Sandbox-Id"]}}
    return make(env, boundary=b, upstreams=ups, **(over or {}))[0]


def said(gw):
    """The `boundary` of each signed checkpoint, None for one without."""
    return [
        rc.open_envelope(r.envelope, {"cs-gateway/1": _pub(gw)}).payload.get("boundary")
        for r in gw.spool.pending(10_000)[0]
        if r.kind == "checkpoint"
    ]


async def result(gw, reached):
    begun = json.loads((await gw.begin_probe()).body)
    a = await gw.end_probe(begun["check"], reached(begun["targets"]))
    return begun["targets"], json.loads(a.body)


@run
async def test_what_the_probe_reached_and_what_the_backend_refused_is_signed(
    env,  # noqa: F811
    listening,
    elsewhere,
    monkeypatch,
):
    gw = with_boundary(env, listening, monkeypatch, also=[f"db.test:{listening}", "gone.test:5432"])
    await reset("gw-bound")
    targets, out = await result(gw, lambda t: {name: name == f"db.test:{listening}" for name in t})
    # by the name, and by the address the gateway knows it as
    assert targets["upstream backend"] == [["backend.test", listening], ["192.0.2.7", listening]]
    assert "gone.test:5432" not in targets  # nobody can connect to it, so failing to says nothing
    assert out["tools"]["execute_refund"] == {"network": "closed", "token": "refused"}
    assert out["tools"]["lookup_order"] == {"network": "closed", "token": "unknown"}
    # its server is on localhost, which is another machine for the agent
    assert out["tools"]["search_knowledge_base"] == {"network": "unknown", "token": "unknown"}
    assert out["addresses"] == {f"db.test:{listening}": "open", "gone.test:5432": "unknown"}
    await gw.checkpoint()
    signed, after = said(gw)
    assert after is None and {k: signed[k] for k in out} == out and signed["at"]


@run
async def test_a_backend_that_takes_a_call_without_a_token_is_found(env, listening, elsewhere, monkeypatch):  # noqa: F811
    gw = with_boundary(env, listening, monkeypatch)
    for enforcement, found in (("strict", "refused"), ("legacy", "not_refused")):
        await reset("gw-bound", enforcement=enforcement)
        _, out = await result(gw, lambda t: dict.fromkeys(t, True))
        assert out["tools"]["execute_refund"] == {"network": "open", "token": found}
        alone = {**out, "tools": {"execute_refund": out["tools"]["execute_refund"]}}
        assert boundary.closed(alone) == (found == "refused")


@run
async def test_a_backend_that_refuses_everybody_has_shown_nothing(env, listening, elsewhere, monkeypatch):  # noqa: F811
    gw = with_boundary(env, listening, monkeypatch)
    await reset("gw-bound")
    monkeypatch.setenv("CS_GATEWAY_TOKEN_KEY", "another-key-than-the-gateway-has")
    _, out = await result(gw, lambda t: {})
    assert out["tools"]["execute_refund"] == {"network": "unknown", "token": "unknown"}


@run
async def test_a_check_is_answered_once_and_in_time(env, listening, elsewhere, monkeypatch):  # noqa: F811
    gw = with_boundary(env, listening, monkeypatch, refusals={})
    check = json.loads((await gw.begin_probe()).body)["check"]
    assert (await gw.end_probe(check, {})).status == 200
    assert (await gw.end_probe(check, {})).status == 409
    late = json.loads((await gw.begin_probe()).body)["check"]
    monkeypatch.setattr(boundary, "OPEN_FOR_S", -1)
    assert (await gw.end_probe(late, {})).status == 409
    assert len(said(gw)) == 1


@run
async def test_only_the_probes_own_token_opens_it(env, listening, elsewhere, monkeypatch):  # noqa: F811
    async def ask(gw, token):
        app = httpx.ASGITransport(app=create_app(gw, background=False))
        async with httpx.AsyncClient(transport=app, base_url="http://gw") as c:
            h = {"Authorization": f"Bearer {token}"}
            answers = [await c.get("/boundary", headers=h), await c.post("/boundary")]
            return [a.status_code for a in answers]

    gw = with_boundary(env, listening, monkeypatch)
    assert await ask(gw, PROBE) == [200, 401]
    assert await ask(gw, AGENT_KEY) == [401, 401]
    gw.spool._held.close()
    assert await ask(make(env)[0], PROBE) == [404, 404]


def test_a_boundary_that_shows_nothing_is_refused_at_the_start(env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CS_PROBE_TOKEN", PROBE)
    b = {"token": "env:CS_PROBE_TOKEN"}
    for wrong, why in (
        ({"boundary": {**b, "refusals": {"lookup_order": {"arguments": {}}}}}, "enforced"),
        ({"boundary": {**b, "refusals": {"execute_refund": REFUND}}, "token_key": None}, "needs the key"),
        ({"boundary": {**b, "also": ["db"]}}, "also"),
    ):
        with pytest.raises(ConfigError, match=why):
            load_config(CONFIG, wrong)
    with pytest.raises(ConfigError, match="agent's credential"):
        make(env, boundary={"token": "env:CS_GATEWAY_AGENT_KEY"})


@pytest.fixture
def served(env, listening, elsewhere, monkeypatch):  # noqa: F811
    """The gateway as a server, and what `agentrel-gateway probe` finds with it."""
    gw = with_boundary(env, listening, monkeypatch, over=NO_MCP, also=[f"db.test:{listening}"])
    server = uvicorn.Server(uvicorn.Config(create_app(gw, background=False), port=0, log_level="error"))
    asyncio.run(reset("gw-bound"))
    t = threading.Thread(target=server.run)
    t.start()
    while not server.started:
        assert t.is_alive()
    monkeypatch.setenv("AGENTREL_PROBE_TOKEN", PROBE)
    yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    server.should_exit = True
    t.join()


def test_the_probe_says_what_it_reached_by_its_exit_code(served, monkeypatch, capsys):
    connects = boundary._connects
    assert boundary.probe(served) == 1  # the names are reached
    out = capsys.readouterr()
    assert "reached upstream backend at backend.test" in out.err and "lookup_order: network open" in out.err
    assert json.loads(out.out)["tools"]["execute_refund"] == {"network": "open", "token": "refused"}

    # an agent that has no route out: the gateway still can connect
    pool = lambda a: False if threading.current_thread().name.startswith("ThreadPool") else connects(a)  # noqa: E731
    monkeypatch.setattr(boundary, "_connects", pool)
    assert boundary.probe(served) == 0
    assert "reached" not in capsys.readouterr().err

    monkeypatch.setenv("AGENTREL_PROBE_TOKEN", "wrong")
    assert boundary.probe(served) == 2
    monkeypatch.delenv("AGENTREL_PROBE_TOKEN")
    assert boundary.probe(served) == 2


@run
async def test_the_forwarder_passes_on_both_ways_and_survives_a_target_that_is_away():
    async def shout(reader, writer):
        writer.write((await reader.read()).upper())  # answers when the other side has said all
        writer.close()

    async def say(port, text):
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(text)
        writer.write_eof()
        got = await reader.read()
        writer.close()
        return got

    target = await asyncio.start_server(shout, "127.0.0.1", 0)
    to = ("127.0.0.1", target.sockets[0].getsockname()[1])
    server = await boundary.forward("127.0.0.1", 0, to)
    port = server.sockets[0].getsockname()[1]
    big = b"a" * 1_000_000
    assert await asyncio.gather(say(port, b"one"), say(port, big)) == [b"ONE", big.upper()]
    target.close()
    await target.wait_closed()
    assert await say(port, b"nobody") == b""
    target = await asyncio.start_server(shout, *to)  # a new container under the same name
    assert await say(port, b"again") == b"AGAIN"
    server.close()
    target.close()
