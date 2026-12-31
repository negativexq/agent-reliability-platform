"""MCP through the tool gateway (ADR-0021 stage 5), in process against the demo's helpdesk MCP
server and its authorization server: the gateway lists and calls MCP tools for the agent over
`/mcp` and over `POST /tools/{tool}`, takes its own token with the client credentials grant
(for the server's URL, only from the configured issuer), never sends the agent's credential,
signs a receipt for every outcome, and speaks to a 2026-07-28 server in single requests."""

import asyncio
import json

import httpx
import httpx2
import mcp_types as types
import pytest
import yaml
from agentrel_gateway import ToolGateway, load_config
from agentrel_gateway.app import create_app
from agentrel_gateway.config import ConfigError
from agentrel_gateway.service import META_DECISION, META_RECEIPT, write_signing_key
from agentrel_guardrails import receipts as rc
from cs_demo import backend as cs_backend
from cs_demo import helpdesk_mcp
from mcp.client.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp_types import HEADER_MISMATCH

from tests.unit.test_gateway import AGENT_KEY, CONFIG, TOKEN_KEY, Recorder, reset, run
from tests.unit.test_gateway import receipts as opened

SECRET = "helpdesk-test-secret-0123456789"
TRACE, SPAN = "4bf92f3577b34da6a3ce929d0e0e4736", "00f067aa0ba902b7"


class Wire(httpx2.AsyncBaseTransport):
    """The backend (with the helpdesk MCP server), recording every request the gateway sent.
    It can also behave as a server that is down (`fail`), knows only the `initialize` era
    (`legacy`), is slow (`delay_s`), answers `tools/call` with a JSON-RPC error (`call_error`),
    or refuses `tools/call` with HEADER_MISMATCH until the caller has listed the tools, as a
    server does for a tool that mirrors arguments into headers (`mismatch`)."""

    def __init__(
        self,
        fail: bool = False,
        legacy: bool = False,
        delay_s: float = 0,
        call_error: int | None = None,
        mismatch: bool = False,
    ) -> None:
        self.inner = httpx2.ASGITransport(app=cs_backend.app)
        self.requests: list[httpx2.Request] = []
        self.bodies: list[dict] = []
        self.fail, self.legacy, self.delay_s = fail, legacy, delay_s
        self.call_error, self.mismatch, self.listed = call_error, mismatch, False

    @staticmethod
    def _answer(request: httpx2.Request, status: int, payload: dict | str) -> httpx2.Response:
        body = payload if isinstance(payload, str) else json.dumps(payload)
        return httpx2.Response(
            status, content=body.encode(), headers={"content-type": "application/json"}, request=request
        )

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        body = await request.aread()
        msg = json.loads(body) if request.url.path == "/mcp" and body else None
        if msg is not None:
            self.bodies.append(msg)
        if self.fail:
            raise httpx2.ConnectError("refused", request=request)
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        is_mcp = msg is not None and request.headers.get("authorization", "").startswith("Bearer ")
        if is_mcp and self.legacy and request.headers.get("mcp-protocol-version") == "2026-07-28":
            # a server from before 2026-07-28 does not know the per-request headers
            return self._answer(request, 400, "Bad Request: missing session")
        if is_mcp and msg.get("method") == "tools/list":
            self.listed = True
        if is_mcp and msg.get("method") == "tools/call":
            if self.mismatch and not self.listed:
                error = {"code": HEADER_MISMATCH, "message": "Mcp-Param-Query header missing"}
                return self._answer(request, 400, {"jsonrpc": "2.0", "id": msg["id"], "error": error})
            if self.call_error is not None:
                error = {"code": self.call_error, "message": "the tool broke"}
                return self._answer(request, 200, {"jsonrpc": "2.0", "id": msg["id"], "error": error})
        return await self.inner.handle_async_request(request)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CS_GATEWAY_AGENT_KEY", AGENT_KEY)
    monkeypatch.setenv("CS_GATEWAY_TOKEN_KEY", TOKEN_KEY)
    write_signing_key(tmp_path / "gateway.key")
    return {"dir": tmp_path}


@pytest.fixture(autouse=True)
def helpdesk(monkeypatch):
    monkeypatch.setenv("CS_HELPDESK_CLIENT_SECRET", SECRET)
    helpdesk_mcp.token_requests.clear()
    helpdesk_mcp.calls.clear()
    helpdesk_mcp.revoke_all()


def make(env, policy_tools: dict | None = None, wire: Wire | None = None, **over) -> tuple[ToolGateway, Wire]:
    overrides = {
        "signing": {"key_id": "cs-gateway/1", "key_file": str(env["dir"] / "gateway.key")},
        "spool_dir": str(env["dir"] / "spool"),
        **over,
    }
    if policy_tools:
        policy = yaml.safe_load((CONFIG.parent / "../src/cs_demo/guardrails.yaml").read_text())
        # a tool that takes an order's number under its name has to say so itself (ADR-0073)
        policy["tools"].update({k: {"labels": [], "touches": {}, **v} for k, v in policy_tools.items()})
        (env["dir"] / "policy.yaml").write_text(yaml.safe_dump(policy))
        overrides["policy"] = str(env["dir"] / "policy.yaml")
        if "escalate_to_human" in policy_tools:  # with its rule goes what only this rule asks for
            facts = yaml.safe_load(CONFIG.read_text())["facts"]
            overrides.setdefault("facts", {k: v for k, v in facts.items() if k != "caller"})
    wire = wire or Wire()
    gw = ToolGateway(load_config(CONFIG, overrides), upstream_transport=Recorder(), mcp_transport=wire)
    return gw, wire


def receipts(gw: ToolGateway) -> list[rc.CallReceipt]:
    return [rc.CallReceipt.model_validate(o.payload) for o in opened(gw)]


def headers(sandbox: str, **extra: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {AGENT_KEY}", "X-Session-Id": sandbox, "X-Sandbox-Id": sandbox, **extra}


def agent(gw: ToolGateway, sandbox: str, extra: dict[str, str] | None = None, **kw) -> Client:
    """The agent's MCP client, pointed at the gateway's /mcp."""
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=create_app(gw, background=False)),
        headers=headers(sandbox, **(extra or {})),
    )
    return Client(streamable_http_client("http://gateway/mcp", http_client=http), cache=None, **kw)


# ---------------------------------------------------------------- over /mcp


@run
async def test_the_agent_lists_the_configured_tools_as_the_server_describes_them(env):
    gw, _ = make(env)
    await reset("mcp-s1")
    async with agent(gw, "mcp-s1") as c:
        listed = {t.name: t for t in (await c.list_tools()).tools}
    assert set(listed) == {"search_knowledge_base", "get_refund_policy"}
    assert listed["search_knowledge_base"].input_schema["required"] == ["query"]


@run
async def test_the_mcp_face_refuses_an_unknown_credential(env):
    gw, wire = make(env)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=create_app(gw, background=False))) as h:
        r = await h.post(
            "http://gateway/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={
                "Authorization": "Bearer not-the-agent",
                "Accept": "application/json, text/event-stream",
            },
        )
    assert r.status_code == 401
    assert r.headers["www-authenticate"].startswith("Bearer")
    assert wire.requests == []


@run
async def test_an_mcp_call_goes_out_in_the_gateways_own_name_and_is_signed(env):
    gw, _ = make(env)
    await reset("mcp-s2")
    meta = {"traceparent": f"00-{TRACE}-{SPAN}-01", "agentrel/tool_call_id": "call_42"}
    async with agent(gw, "mcp-s2") as c:
        result = await c.call_tool("search_knowledge_base", {"query": "iade süresi"}, meta=meta)
    assert not result.is_error
    assert result.structured_content["documents"]
    assert result.meta[META_DECISION] == "ALLOW"
    # the agent talks to the gateway: the server behind it does not stamp the answer
    assert result.meta.get("io.modelcontextprotocol/serverInfo", {}).get("name") != "cs-helpdesk"

    [p] = receipts(gw)
    assert str(p.receipt_id) == result.meta[META_RECEIPT]
    assert (p.tool, p.decision, p.mode) == ("search_knowledge_base", "ALLOW", "enforce")
    assert (p.context.trace_id, p.context.span_id, p.context.tool_call_id) == (TRACE, SPAN, "call_42")
    assert p.context.session_id == "mcp-s2"
    assert p.upstream.status == 200 and p.upstream.result_digest.startswith("sha256:")
    assert p.args_preview == {"query": "iade süresi"}

    # the gateway took a token for the server's URL, as its own client, from the configured issuer
    [t] = helpdesk_mcp.token_requests
    assert t == {
        "grant_type": "client_credentials",
        "client_id": "cs-gateway",
        "resource": "http://localhost:8101/mcp",
        "scope": "helpdesk:read",
        "auth": "basic",
    }
    assert {c["client_id"] for c in helpdesk_mcp.calls} == {"cs-gateway"}
    assert {c["sandbox"] for c in helpdesk_mcp.calls} == {"mcp-s2"}  # forwarded, as configured


@run
async def test_the_agents_credential_never_reaches_the_mcp_server(env):
    gw, wire = make(env)
    await reset("mcp-s3")
    async with agent(gw, "mcp-s3") as c:
        await c.call_tool("search_knowledge_base", {"query": "iade"})
    assert wire.requests
    for req in wire.requests:
        assert AGENT_KEY not in req.headers.get("authorization", "")
        assert AGENT_KEY not in (await req.aread()).decode(errors="replace")


@run
async def test_the_trace_context_goes_on_to_the_server(env):
    gw, wire = make(env)
    await reset("mcp-s4")
    async with agent(gw, "mcp-s4") as c:
        await c.call_tool(
            "search_knowledge_base", {"query": "iade"}, meta={"traceparent": f"00-{TRACE}-{SPAN}-01"}
        )
    [call] = [b for b in wire.bodies if b.get("method") == "tools/call"]
    assert call["params"]["_meta"]["traceparent"] == f"00-{TRACE}-{SPAN}-01"


@run
async def test_a_guardrail_refusal_is_an_error_result_with_its_receipt(env):
    gw, wire = make(
        env, {"search_knowledge_base": {"authentication": "none", "rate_limit": {"max": 1, "per": "session"}}}
    )
    await reset("mcp-s5")
    async with agent(gw, "mcp-s5") as c:
        first = await c.call_tool("search_knowledge_base", {"query": "iade"})
        calls_before = len(helpdesk_mcp.calls)
        second = await c.call_tool("search_knowledge_base", {"query": "iade"})
    assert not first.is_error
    assert second.is_error and second.meta[META_DECISION] == "BLOCK"
    assert second.structured_content["error"]["code"] == "guardrail"
    assert len(helpdesk_mcp.calls) == calls_before  # refused calls never reach the server
    assert [r.decision for r in receipts(gw)] == ["ALLOW", "BLOCK"]
    assert str(receipts(gw)[1].receipt_id) == second.meta[META_RECEIPT]


@run
async def test_a_tool_without_a_route_is_refused_and_signed(env):
    gw, _ = make(env)
    async with agent(gw, "mcp-s6") as c:
        result = await c.call_tool("delete_everything", {})
    assert result.is_error
    [r] = receipts(gw)
    assert r.decision == "BLOCK" and r.tool == "delete_everything"


@run
async def test_the_session_may_come_in_meta(env):
    gw, _ = make(env)
    await reset("mcp-s7")
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=create_app(gw, background=False)),
        headers={"Authorization": f"Bearer {AGENT_KEY}", "X-Sandbox-Id": "mcp-s7"},
    )
    async with Client(streamable_http_client("http://gateway/mcp", http_client=http), cache=None) as c:
        without = await c.call_tool("search_knowledge_base", {"query": "iade"})
        within = await c.call_tool(
            "search_knowledge_base", {"query": "iade"}, meta={"agentrel/session_id": "mcp-s7"}
        )
    assert without.is_error and without.structured_content["error"]["code"] == "session_required"
    assert not within.is_error
    assert [r.context.session_id for r in receipts(gw)] == ["mcp-s7"]


@run
async def test_an_older_mcp_client_is_served_too(env):
    gw, _ = make(env)
    await reset("mcp-s8")
    async with agent(gw, "mcp-s8", mode="legacy") as c:
        assert c.protocol_version != "2026-07-28"
        result = await c.call_tool("search_knowledge_base", {"query": "iade"})
    assert not result.is_error and result.meta[META_DECISION] == "ALLOW"


# ---------------------------------------------------------------- over HTTP, and the upstream side


@run
async def test_the_http_face_calls_mcp_tools_and_answers_with_the_mcp_result(env):
    gw, _ = make(env)
    await reset("mcp-s9")
    verified = await gw.call("verify_customer", {"customer_id": "C-1001", "code": "4321"}, headers("mcp-s9"))
    assert verified.status == 200  # get_refund_policy is for authenticated callers
    a = await gw.call("get_refund_policy", {}, headers("mcp-s9"))
    assert a.status == 200
    assert a.headers["x-agentrel-protocol"] == "mcp"
    assert a.headers["x-agentrel-decision"] == "ALLOW"
    body = json.loads(a.body)
    assert body["structuredContent"]["approval_threshold"] == 5000.0
    # the observer saw the structured result: the policy is now a fact of the session
    facts = gw.sessions[("cs-agent", "mcp-s9")].facts
    assert facts.get("refund_policy", {}).get("approval_threshold") == 5000.0


@run
async def test_the_token_is_kept_and_taken_again_when_the_server_refuses_it(env):
    gw, _ = make(env)
    await reset("mcp-s10")
    for _ in range(2):
        assert (await gw.call("search_knowledge_base", {"query": "iade"}, headers("mcp-s10"))).status == 200
    assert len(helpdesk_mcp.token_requests) == 1
    helpdesk_mcp.revoke_all()  # as when the authorization server restarts
    assert (await gw.call("search_knowledge_base", {"query": "iade"}, headers("mcp-s10"))).status == 200
    assert len(helpdesk_mcp.token_requests) == 2


@run
async def test_a_2026_server_is_called_in_one_request_once_known(env):
    gw, wire = make(env)
    await reset("mcp-s11")
    await gw.call("search_knowledge_base", {"query": "iade"}, headers("mcp-s11"))
    assert gw.mcp["helpdesk"].mode == "2026-07-28"
    wire.requests.clear()
    await gw.call("search_knowledge_base", {"query": "iade"}, headers("mcp-s11"))
    assert [(r.method, r.url.path) for r in wire.requests] == [("POST", "/mcp")]


@run
async def test_credentials_go_only_to_the_configured_issuer(env):
    raw = yaml.safe_load(CONFIG.read_text())["mcp_servers"]
    raw["helpdesk"]["auth"]["issuer"] = "http://auth.elsewhere.test"
    gw, _ = make(env, mcp_servers=raw, tool_definitions=None)
    await reset("mcp-s12")
    a = await gw.call("search_knowledge_base", {"query": "iade"}, headers("mcp-s12"))
    assert a.status == 502 and json.loads(a.body)["error"]["code"] == "upstream_auth"
    assert not helpdesk_mcp.token_requests  # the secret was never sent
    [r] = receipts(gw)
    assert r.decision == "ALLOW" and r.reason.startswith("upstream authorization failed")
    assert r.upstream.status is None


@run
async def test_a_wrong_secret_is_an_authorization_failure(env, monkeypatch):
    monkeypatch.setenv("CS_HELPDESK_CLIENT_SECRET", "not-the-secret-0123456789")
    gw, _ = make(env)
    monkeypatch.setenv("CS_HELPDESK_CLIENT_SECRET", SECRET)  # the server's
    await reset("mcp-s13")
    a = await gw.call("search_knowledge_base", {"query": "iade"}, headers("mcp-s13"))
    assert json.loads(a.body)["error"]["code"] == "upstream_auth"
    assert not helpdesk_mcp.calls


@run
async def test_an_unreachable_server_is_signed_as_such(env):
    gw, _ = make(env, wire=Wire(fail=True), tool_definitions=None)
    async with agent(gw, "mcp-s14") as c:
        result = await c.call_tool("search_knowledge_base", {"query": "iade"})
    assert result.is_error and result.structured_content["error"]["code"] == "upstream_unreachable"
    [r] = receipts(gw)
    assert r.reason.startswith("upstream unreachable")
    # listing skips a server that is down instead of failing
    async with agent(gw, "mcp-s14") as c:
        assert (await c.list_tools()).tools == []


@run
async def test_a_critical_mcp_tool_gets_the_gateways_capability_token(env):
    gw, wire = make(env, {"get_refund_policy": {"authentication": "none", "critical": True}}, facts={})
    await reset("mcp-s15")
    await gw.call("get_refund_policy", {}, headers("mcp-s15"))
    [call] = [b for b in wire.bodies if b.get("method") == "tools/call"]
    token = call["params"]["_meta"]["agentrel/token"]
    [r] = receipts(gw)
    assert r.token_nonce and r.token_nonce in json.dumps(_claims(token))


def _claims(token: str) -> dict:
    import base64

    body = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))


# ---------------------------------------------------------------- configuration


def _config(env, **over):
    return load_config(
        CONFIG,
        {"signing": {"key_id": "k", "key_file": str(env["dir"] / "gateway.key")}, "spool_dir": "s", **over},
    )


def _helpdesk(**changes) -> dict:
    raw = yaml.safe_load(CONFIG.read_text())["mcp_servers"]
    raw["helpdesk"].update(changes)
    return raw


@pytest.mark.parametrize(
    ("servers", "message"),
    [
        (_helpdesk(tools={"lookup_order": {}}), "already a tool"),
        (_helpdesk(headers={"Authorization": "Bearer x"}), "own access token"),
        (_helpdesk(forward_headers=["Authorization"]), "no token passthrough"),
        (
            _helpdesk(
                auth={"issuer": "http://a", "client_id": "c", "client_secret": "s", "private_key_file": "k"}
            ),
            "not both",
        ),
        (_helpdesk(tools={"x": {"approval": {"tool": "nowhere"}}}), "not a route"),
    ],
)
def test_the_configuration_is_checked(env, servers, message):
    with pytest.raises(ConfigError, match=message):
        _config(env, mcp_servers=servers)


def test_the_command_line_points_an_mcp_server_elsewhere(env):
    from agentrel_gateway.__main__ import _overrides

    class Args:
        config = str(CONFIG)
        key_file = spool_dir = platform = None
        upstream: list[str] = []
        mcp_server = ["helpdesk=http://demo-backend:8101/mcp"]
        mcp_issuer = ["helpdesk=http://demo-backend:8101"]

    over = _overrides(Args())
    assert over["mcp_servers"]["helpdesk"]["url"] == "http://demo-backend:8101/mcp"
    assert over["mcp_servers"]["helpdesk"]["auth"]["issuer"] == "http://demo-backend:8101"
    Args.mcp_issuer = ["nowhere=http://x"]
    with pytest.raises(ConfigError):
        _overrides(Args())


def test_a_result_is_digested_without_its_meta():
    from agentrel_gateway.service import _result_digest

    plain = types.CallToolResult(content=[types.TextContent(type="text", text="ok")])
    tagged = plain.model_copy(update={"meta": {"agentrel/receipt": "r"}})
    assert _result_digest(plain) == _result_digest(tagged)


@run
async def test_chaos_faults_of_the_backend_apply_to_its_mcp_tools(env):
    gw, _ = make(env)
    await reset("mcp-s16")
    faults = [
        {
            "target": "policy-service",
            "type": "missing_fields",
            "fields": ["approval_threshold"],
            "occurrences": 1,
        },
        {"target": "policy-service", "type": "http_error", "status_code": 503, "occurrences": 1},
    ]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=cs_backend.app), base_url="http://b") as c:
        assert (await c.post("/sandboxes/mcp-s16/faults", json={"faults": faults})).status_code == 200
    await gw.call("verify_customer", {"customer_id": "C-1001", "code": "4321"}, headers("mcp-s16"))
    first = json.loads((await gw.call("get_refund_policy", {}, headers("mcp-s16"))).body)
    assert "approval_threshold" not in first["structuredContent"]
    second = json.loads((await gw.call("get_refund_policy", {}, headers("mcp-s16"))).body)
    assert second["isError"] and second["structuredContent"]["error"]["status"] == 503
    # the server answered, so the receipt says so; that the tool failed is its reason
    r = receipts(gw)[-1]
    assert r.upstream.status == 200 and r.reason == "the tool reported an error"
    assert r.upstream.tool_error is True  # the protocol succeeded, the call did not
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=cs_backend.app), base_url="http://b") as c:
        log = (await c.get("/sandboxes/mcp-s16/faults")).json()["log"]
    assert [e["type"] for e in log] == ["missing_fields", "http_error"]


# ---------------------------------------------------------------- the paths a server can take


def _helpdesk_auth(**auth) -> dict:
    raw = yaml.safe_load(CONFIG.read_text())["mcp_servers"]
    raw["helpdesk"]["auth"] = {k: v for k, v in {**raw["helpdesk"]["auth"], **auth}.items() if v is not None}
    return raw


@run
async def test_the_gateway_may_prove_itself_with_a_signed_jwt(env, monkeypatch):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    (env["dir"] / "client.pem").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    monkeypatch.setenv("CS_HELPDESK_CLIENT_PUBLIC_KEY", public.decode())
    monkeypatch.delenv("CS_HELPDESK_CLIENT_SECRET")  # the server takes the assertion only
    servers = _helpdesk_auth(client_secret=None, private_key_file=str(env["dir"] / "client.pem"))
    gw, _ = make(env, mcp_servers=servers)
    await reset("mcp-j1")
    a = await gw.call("search_knowledge_base", {"query": "iade"}, headers("mcp-j1"))
    assert a.status == 200, a.body
    [t] = helpdesk_mcp.token_requests
    assert t["auth"] == "jwt" and t["resource"] == "http://localhost:8101/mcp"
    # a key the server does not know gets nothing
    other = ec.generate_private_key(ec.SECP256R1())
    (env["dir"] / "client.pem").write_bytes(
        other.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    helpdesk_mcp.revoke_all()
    gw2, _ = make(env, mcp_servers=servers, spool_dir=str(env["dir"] / "spool2"))
    a = await gw2.call("search_knowledge_base", {"query": "iade"}, headers("mcp-j1"))
    assert json.loads(a.body)["error"]["code"] == "upstream_auth"


@run
async def test_a_server_from_before_2026_gets_the_initialize_handshake(env):
    gw, wire = make(env, wire=Wire(legacy=True))
    await reset("mcp-l1")
    a = await gw.call("search_knowledge_base", {"query": "iade"}, headers("mcp-l1"))
    assert a.status == 200, a.body
    assert gw.mcp["helpdesk"].mode == "legacy"
    wire.bodies.clear()
    a = await gw.call("search_knowledge_base", {"query": "iade"}, headers("mcp-l1"))
    assert a.status == 200
    # known as legacy: no probe again, one short session per call
    methods = [b.get("method") for b in wire.bodies]
    assert methods == ["initialize", "notifications/initialized", "tools/call"]
    assert [r.decision for r in receipts(gw)] == ["ALLOW", "ALLOW"]


@run
async def test_a_slow_server_is_a_timeout_and_is_signed(env):
    servers = yaml.safe_load(CONFIG.read_text())["mcp_servers"]
    servers["helpdesk"]["timeout_s"] = 0.3
    gw, wire = make(env, mcp_servers=servers, wire=Wire(delay_s=1), tool_definitions=None)

    async def late():
        a = await gw.call("search_knowledge_base", {"query": "iade"}, headers("mcp-t1"))
        assert a.status == 504 and json.loads(a.body)["error"]["code"] == "upstream_timeout"
        return receipts(gw)[-1]

    # it did not even say which version it speaks, so the call was not sent
    r = await late()
    assert r.reason.startswith("upstream timeout") and r.upstream.unknown is False
    wire.delay_s = 0
    await reset("mcp-t1")
    assert (await gw.call("search_knowledge_base", {"query": "iade"}, headers("mcp-t1"))).status == 200
    wire.delay_s = 1
    r = await late()
    assert r.reason.startswith("upstream timeout") and r.upstream.status is None
    # connected, then no answer: the call may have run, so its outcome is unknown (an MCP route
    # has no lookup, so the platform's finding asks a person)
    assert r.upstream.unknown is True and "outcome unknown" in r.reason
    assert gw.health()["unresolved"] == 0


def test_a_connection_that_never_opened_is_unreachable_not_unknown():
    import httpx2 as httpx2_
    from agentrel_gateway.mcp_client import _classify

    assert _classify(httpx2_.ConnectTimeout("no")).kind == "unreachable"
    assert _classify(httpx2_.ReadTimeout("no")).kind == "timeout"


@run
async def test_a_protocol_error_is_signed_and_the_era_is_found_again(env):
    gw, _ = make(env, wire=Wire(call_error=-32603))
    await reset("mcp-p1")
    a = await gw.call("search_knowledge_base", {"query": "iade"}, headers("mcp-p1"))
    assert a.status == 502 and json.loads(a.body)["error"]["code"] == "upstream_protocol"
    assert "-32603" in json.loads(a.body)["error"]["message"]
    [r] = receipts(gw)
    assert r.reason.startswith("upstream protocol error")
    assert gw.mcp["helpdesk"].mode == "auto"  # the next call probes the server again


@run
async def test_header_mismatch_falls_back_to_the_full_call(env):
    gw, wire = make(env, wire=Wire(mismatch=True), tool_definitions=None)
    await reset("mcp-h1")
    a = await gw.call("search_knowledge_base", {"query": "iade"}, headers("mcp-h1"))
    assert a.status == 200, a.body
    methods = [b.get("method") for b in wire.bodies]
    # refused, then listed (to learn the mirrored headers) and sent again, which goes through
    calls = [i for i, m in enumerate(methods) if m == "tools/call"]
    assert len(calls) >= 2 and "tools/list" in methods[calls[0] : calls[-1]]
    assert len(receipts(gw)) == 1
