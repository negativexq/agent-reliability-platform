"""What the gateway makes of answers it cannot take: too large, cut off, or never sent (ADR-0021). The agent
must not run it out of memory through a tool, and a call that went out is never told as one that did not."""

import gzip
import json

import httpx
import httpx2
import pytest
import yaml
from agentrel_gateway.config import ConfigError
from agentrel_guardrails import receipts as rc

from tests.unit.test_gateway import AUTH, CONFIG, chain_ok, reset, run
from tests.unit.test_gateway import receipts as signed
from tests.unit.test_gateway_mcp import Wire, env, headers, helpdesk, make  # noqa: F401 - fixtures

LIMIT = 200_000
ASK = {"query": "iade"}


class Endless(httpx.AsyncByteStream):
    """Goes on until nobody reads any more, and knows how much was read."""

    def __init__(self, chunk: bytes = b"x" * 10_000, n: int = 10_000) -> None:
        self.chunk, self.n, self.sent, self.closed = chunk, n, 0, False

    async def __aiter__(self):
        for _ in range(self.n):
            self.sent += len(self.chunk)
            yield self.chunk

    async def aclose(self) -> None:
        self.closed = True


class Backend(httpx.AsyncBaseTransport):
    def __init__(self, stream, status=200, **head) -> None:
        self.stream, self.status, self.head, self.asked = stream, status, head, []

    async def handle_async_request(self, request):
        self.asked.append(request)
        head = {k.replace("_", "-"): v for k, v in self.head.items()}
        return httpx.Response(self.status, headers=head, stream=self.stream, request=request)


def receipts(gw) -> list[rc.CallReceipt]:
    return [rc.CallReceipt.model_validate(r.payload) for r in signed(gw)]


def error(a) -> dict:
    return json.loads(a.body)["error"]


async def lookup(gw, sandbox="big"):
    h = {**AUTH, "X-Session-Id": sandbox, "X-Sandbox-Id": sandbox}
    return await gw.call("get_session", {}, h)


@run
async def test_an_answer_without_an_end_is_not_read_to_the_end(env):  # noqa: F811
    gw, _ = make(env, max_response_bytes=LIMIT)
    stream = Endless()
    gw.upstream_transport = Backend(stream, status=201)
    a = await lookup(gw)
    assert a.status == 502 and error(a)["code"] == "upstream_too_large"
    assert "the call was made" in error(a)["message"]
    assert stream.sent <= LIMIT + 10_000 and stream.closed
    (r,) = receipts(gw)
    # it was made and it was answered: that is known, and what it said is not
    assert r.upstream.status == 201 and r.upstream.result_digest is None and not r.upstream.unknown
    assert "larger than 200000 bytes" in r.reason
    chain_ok(gw)


@run
async def test_the_limit_is_for_what_comes_out_of_a_compressed_answer(env):  # noqa: F811
    gw, _ = make(env, max_response_bytes=LIMIT)
    small = gzip.compress(b"0" * 5_000_000)
    assert len(small) < LIMIT / 10
    gw.upstream_transport = backend = Backend(Endless(small, 1), content_encoding="gzip")
    assert error(await lookup(gw))["code"] == "upstream_too_large"
    assert backend.asked[0].headers["accept-encoding"] == "identity"  # it was asked not to
    body = b'{"authenticated": false}'
    gw.upstream_transport = Backend(Endless(gzip.compress(body), 1), content_encoding="gzip")
    a = await lookup(gw)
    assert a.status == 200 and a.body == body and "content-encoding" not in a.headers


@run
async def test_an_answer_at_the_limit_is_taken(env):  # noqa: F811
    gw, _ = make(env, max_response_bytes=LIMIT)
    gw.upstream_transport = Backend(Endless(b"[" + b"1" * (LIMIT - 2) + b"]", 1))
    assert (await lookup(gw)).status == 200
    gw.upstream_transport = Backend(Endless(b"[" + b"1" * (LIMIT - 1) + b"]", 1))
    assert (await lookup(gw)).status == 502


# ------------------------------------------------------------------ MCP


class Odd(Wire):
    """The helpdesk, except for `tools/call`."""

    answer = None

    async def handle_async_request(self, request):
        body = await request.aread()
        if self.answer is not None and b'"tools/call"' in body:
            self.requests.append(request)
            return self.answer(request, json.loads(body)["id"])
        return await super().handle_async_request(request)


async def known(env, **over):  # noqa: F811
    """A gateway that has made one call, so that the next is one request."""
    gw, wire = make(env, wire=Odd(), tool_definitions=None, **over)
    await reset("odd")
    assert (await gw.call("search_knowledge_base", ASK, headers("odd"))).status == 200
    return gw, wire


class Stream2(Endless, httpx2.AsyncByteStream):
    pass


@pytest.mark.parametrize("kind", ["application/json", "text/event-stream"])
@run
async def test_an_mcp_answer_without_an_end_is_cut_off(env, kind):  # noqa: F811
    gw, wire = await known(env, max_response_bytes=LIMIT)
    stream = Stream2(b"x" * 10_000 if kind == "application/json" else b": " + b"x" * 9_997 + b"\n")
    wire.answer = lambda request, _: httpx2.Response(
        200, headers={"content-type": kind}, stream=stream, request=request
    )
    a = await gw.call("search_knowledge_base", ASK, headers("odd"))
    assert a.status == 502 and error(a)["code"] == "upstream_too_large"
    assert stream.sent <= LIMIT + 10_000
    r = receipts(gw)[-1]
    # an MCP answer says in its body whether the tool succeeded, and nobody has read it
    assert r.upstream.unknown is True and "larger than 200000 bytes" in r.reason
    wire.answer = None
    assert (await gw.call("search_knowledge_base", ASK, headers("odd"))).status == 200


def lost(request, _):
    raise httpx2.ReadError("reset", request=request)


def refused(request, _):
    raise httpx2.ConnectError("refused", request=request)


def said(status, payload):
    def answer(request, call):
        body = json.dumps({"jsonrpc": "2.0", "id": call, **payload}) if isinstance(payload, dict) else payload
        kind = {"content-type": "application/json"}
        return httpx2.Response(status, content=body.encode(), headers=kind, request=request)

    return answer


@pytest.mark.parametrize(
    "answer, unknown",
    [
        (lost, True),  # was told as "unreachable", as if it had not been sent
        (said(200, '{"half": '), True),
        (said(200, {"result": {"content": 7}}), True),
        (refused, False),
        (said(200, {"error": {"code": -32603, "message": "the tool broke"}}), False),
        (said(400, {"error": {"code": -32602, "message": "no such argument"}}), False),
    ],
    ids=["lost", "half an answer", "not a result", "not connected", "an error", "an error with a status"],
)
@run
async def test_a_call_that_was_sent_and_not_answered_is_of_unknown_outcome(env, answer, unknown):  # noqa: F811
    gw, wire = await known(env)
    wire.answer = answer
    a = await gw.call("search_knowledge_base", ASK, headers("odd"))
    assert a.status == 502
    assert receipts(gw)[-1].upstream.unknown is unknown, receipts(gw)[-1].reason


# ------------------------------------------------------------------ asking an MCP server what happened


class Payouts(Odd):
    """An MCP server that pays, and then loses the connection. `find_payout` is its system of record."""

    def __init__(self) -> None:
        super().__init__()
        self.paid: dict[str, dict] = {}
        self.finds: list[httpx2.Request] = []
        self.reached, self.down, self.odd = True, False, None
        self.answer = self.serve

    def serve(self, request, call):
        params = json.loads(request.content)["params"]
        args = params["arguments"]
        if params["name"] == "pay_out":
            if self.reached:
                self.paid[args["key"]] = args
            raise httpx2.ReadError("reset", request=request)
        self.finds.append(request)
        if self.down:
            raise httpx2.ConnectError("refused", request=request)
        result = self.odd or {"structuredContent": {"payout": self.paid.get(args["idempotency_key"])}}
        return said(200, {"result": {"resultType": "complete", "content": [], **result}})(request, call)


PAY = {"amount": 40, "key": "k-1", "note": "said once"}
LOOKUP = {"tool": "find_payout", "args": {"idempotency_key": "key"}, "found": "payout", "settle_s": 0}


def payouts(env, lookup=None, find_labels=("reads_private",), **pay_out):  # noqa: F811
    servers = yaml.safe_load(CONFIG.read_text())["mcp_servers"]
    pay_out = {"reconcile": {**LOOKUP, **(lookup or {})}, **pay_out}
    servers["helpdesk"]["tools"] = {"pay_out": pay_out, "find_payout": {}}
    policy = {
        "pay_out": {"authentication": "none", "labels": ["changes_state"]},
        "find_payout": {"authentication": "none", "labels": list(find_labels)},
    }
    over = {"mcp_servers": servers, "tool_definitions": None, "facts": {}}
    return make(env, policy_tools=policy, wire=Payouts(), **over)


async def pay(gw):
    a = await gw.call("pay_out", PAY, headers("pay"))
    assert a.status == 502 and receipts(gw)[-1].upstream.unknown is True
    return signed(gw)[-1].payload


def outcome(**one) -> dict:
    return {"committed": 0, "not_committed": 0, "undecided": 0, **one}


@pytest.mark.parametrize("reached, said_", [(True, "committed"), (False, "not_committed")])
@run
async def test_an_mcp_call_without_an_answer_is_looked_up_with_another_mcp_tool(env, reached, said_):  # noqa: F811
    gw, server = payouts(env)
    server.reached = reached
    call = await pay(gw)
    # on disk is what the lookup needs, and nothing else of the call
    (kept,) = gw.unresolved.all()
    assert kept["args"] == {"idempotency_key": "k-1"} and "said once" not in json.dumps(kept)
    assert await gw.reconcile() == outcome(**{said_: 1}) and gw.health()["unresolved"] == 0
    rec = signed(gw)[-1].payload
    assert rec["kind"] == "reconcile" and rec["outcome"] == said_ and rec["reconciles"] == call["receipt_id"]
    assert rec["lookup"]["tool"] == "find_payout" and rec["lookup"]["status"] == 200
    assert rec["lookup"]["result_digest"].startswith("sha256:")
    assert server.finds[0].headers["x-sandbox-id"] == "pay"  # as the call itself was
    chain_ok(gw)


@run
async def test_only_an_answer_of_the_lookup_decides(env):  # noqa: F811
    gw, server = payouts(env)
    await pay(gw)
    no_field = {"structuredContent": {"error": "index rebuilding"}}
    failed = {"isError": True, "structuredContent": {"payout": None}}
    server.down = True
    assert await gw.reconcile() == outcome(undecided=1)
    server.down = False
    for server.odd in (failed, no_field, {"content": [{"type": "text", "text": "not json"}]}):
        gw._looked.clear()  # as if enough time had passed since it asked last
        assert await gw.reconcile() == outcome(undecided=1)
    server.odd = None
    gw._looked.clear()
    assert await gw.reconcile() == outcome(committed=1)


@run
async def test_nothing_found_decides_only_once_the_call_has_settled(env):  # noqa: F811
    gw, server = payouts(env, lookup={"settle_s": 60})
    server.reached = False
    await pay(gw)
    assert await gw.reconcile() == outcome(undecided=1)


@run
async def test_a_crash_after_an_mcp_call_is_looked_up_after_the_restart(env):  # noqa: F811
    gw, server = payouts(env)

    async def die(*_, **__):
        raise SystemExit("killed")

    gw._sign = die
    with pytest.raises(SystemExit):
        await gw.call("pay_out", PAY, headers("pay"))
    gw.spool._held.close()
    again, fresh = payouts(env)
    fresh.paid = server.paid
    assert again.recovered == 1 and again.health()["unresolved"] == 1
    assert await again.reconcile() == outcome(committed=1)


def test_a_lookup_that_does_something_is_refused_at_the_start(env):  # noqa: F811
    for labels in (["changes_state"], ["external_comms"]):
        with pytest.raises(ConfigError, match="'find_payout' only reads"):
            payouts(env, find_labels=labels)
    with pytest.raises(ConfigError, match="not another tool"):
        payouts(env, lookup={"tool": "pay_out"})
    with pytest.raises(ConfigError, match="secret arguments"):
        payouts(env, secret_args=["key"])
