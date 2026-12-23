"""ADR-0034, stage 1: the end user of a call is the one a verified token names, not the one the agent
writes in a header. In process against the demo backend, with a local signer in the place of the
authorization server."""

import base64
import hashlib
import hmac
import json
import time
from pathlib import Path

import httpx
import jwt
import pytest
import yaml
from agentrel_gateway.config import ConfigError, SubjectTokens
from agentrel_gateway.service import META_SUBJECT
from agentrel_gateway.subject import SubjectRefused, Verifier
from agentrel_guardrails import load_policy, policy_digest
from agentrel_guardrails import receipts as rc
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from tests.unit.test_gateway import (  # noqa: F401 - env is a fixture
    AUTH,
    CONFIG,
    call,
    env,
    make,
    receipts,
    reset,
    run,
)
from tests.unit.test_gateway_mcp import agent

ISSUER, AUDIENCE, ACTOR = "https://login.example.test", "cs-gateway", "agent://customer-service"
KEY = ec.generate_private_key(ec.SECP256R1())


def token(sub="C-1001", key=KEY, alg="ES256", kid="k1", headers=None, **claims) -> str:
    now = int(time.time())
    body = {
        "iss": ISSUER,
        "sub": sub,
        "aud": AUDIENCE,
        "exp": now + 300,
        "iat": now,
        "act": {"sub": ACTOR},
        "scope": "orders:read refunds:write",
        **claims,
    }
    body = {k: v for k, v in body.items() if v is not None}
    return jwt.encode(body, key, algorithm=alg, headers={"kid": kid, **(headers or {})})


def user(gw, name: str) -> str:
    return "hmac-sha256:" + hmac.new(gw._user_key, name.encode(), hashlib.sha256).hexdigest()


def subject_config(env, **over) -> dict:  # noqa: F811
    jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(KEY.public_key()))
    file = env["dir"] / "jwks.json"
    file.write_text(json.dumps({"keys": [{**jwk, "kid": "k1", "use": "sig"}]}))
    return {
        "subject": {"issuer": ISSUER, "audience": AUDIENCE, "jwks_file": str(file), **over},
        "agents": [{"credential_id": "cs-agent", "token": "env:CS_GATEWAY_AGENT_KEY", "actor": ACTOR}],
    }


@run
async def test_the_receipt_names_the_user_of_the_token_and_not_of_the_header(env):  # noqa: F811
    gw, _ = make(env, **subject_config(env))
    await reset("sub-1")
    headers = {"X-Subject-Token": token("ayse"), "X-End-User": "bora"}
    assert (await call(gw, "sub-1", "get_session", **headers)).status == 200
    (r,) = receipts(gw)
    assert r.payload["sub"]["end_user"] == user(gw, "ayse")
    assert r.payload["sub"]["verified"] is True


# -------------------------------------------------------------------- a token that does not verify


def _no_alg_none() -> str:
    good = token().split(".")
    head = base64.urlsafe_b64encode(b'{"alg":"none","typ":"JWT","kid":"k1"}').rstrip(b"=").decode()
    return f"{head}.{good[1]}."


def _hs256_with_the_public_key() -> str:
    """The classic confusion: the public key, known to all, used as a shared secret."""
    pem = KEY.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    parts = [
        base64.urlsafe_b64encode(json.dumps(p).encode()).rstrip(b"=").decode()
        for p in ({"alg": "HS256", "kid": "k1"}, jwt.decode(token(), options={"verify_signature": False}))
    ]
    mac = hmac.new(pem, ".".join(parts).encode(), hashlib.sha256).digest()
    return ".".join([*parts, base64.urlsafe_b64encode(mac).rstrip(b"=").decode()])


# Times are taken inside the lambdas: the whole suite can run for longer than the ten minutes below.
BAD = {
    "signature": (lambda: token(key=ec.generate_private_key(ec.SECP256R1())), "subject_token_invalid"),
    "changed after signing": (
        lambda: ".".join([token().split(".")[0], token("C-9").split(".")[1], token().split(".")[2]]),
        "subject_token_invalid",
    ),
    "issuer": (lambda: token(iss="https://other.example.test"), "subject_token_invalid"),
    "audience": (lambda: token(aud="another-gateway"), "subject_token_invalid"),
    "expired": (lambda: token(exp=int(time.time()) - 60), "subject_token_invalid"),
    "not yet valid": (lambda: token(nbf=int(time.time()) + 600), "subject_token_invalid"),
    "alg none": (_no_alg_none, "subject_token_invalid"),
    "alg HS256": (_hs256_with_the_public_key, "subject_token_invalid"),
    "alg not its key's": (
        lambda: token(key=rsa.generate_private_key(65537, 2048), alg="RS256"),
        "subject_token_invalid",
    ),
    "critical header": (lambda: token(headers={"crit": ["x"], "x": 1}), "subject_token_invalid"),
    "unknown key": (lambda: token(kid="k9"), "subject_token_invalid"),
    "no expiry": (lambda: token(exp=None), "subject_token_invalid"),
    "no issuer": (lambda: token(iss=None), "subject_token_invalid"),
    "no audience": (lambda: token(aud=None), "subject_token_invalid"),
    "no user": (lambda: token(sub=None), "subject_token_invalid"),
    "empty user": (lambda: token(sub=""), "subject_token_invalid"),
    "scope is no text": (lambda: token(scope={"a": 1}), "subject_token_invalid"),
    "empty": (lambda: "", "subject_token_invalid"),
    "not a token": (lambda: "ayse", "subject_token_invalid"),
    "too long": (lambda: token(pad="x" * 9000), "subject_token_invalid"),
    "another agent": (lambda: token(act={"sub": "agent://other"}), "subject_actor_mismatch"),
    "no agent": (lambda: token(act=None), "subject_actor_mismatch"),
    "agent only further in": (
        lambda: token(act={"sub": "agent://other", "act": {"sub": ACTOR}}),
        "subject_actor_mismatch",
    ),
}


@pytest.mark.parametrize("name", BAD)
@run
async def test_a_token_that_does_not_verify_is_a_signed_refusal(env, name):  # noqa: F811
    make_token, code = BAD[name]
    gw, backend = make(env, **subject_config(env))
    await reset("sub-bad")
    ans = await call(gw, "sub-bad", "get_session", **{"X-Subject-Token": make_token(), "X-End-User": "bora"})
    assert ans.status == 403 and json.loads(ans.body)["error"]["rule"] == code
    assert backend.requests == []
    (r,) = receipts(gw)
    assert r.payload["decision"] == "BLOCK" and r.payload["reason"].startswith(f"{code}: ")
    assert r.payload["sub"]["verified"] is False and "iss" not in r.payload["sub"]


# -------------------------------------------------------------------- what a verified user means

BY_SUB = {"principal": {"customer_id": "sub"}}
ORDER = {"order_id": "ORD-100"}
REFUND = {"order_id": "ORD-100", "amount": 100.0, "currency": "TRY", "idempotency_key": "idem-0034"}


async def refused(gw, sandbox, tool, args=None, **headers) -> str | None:
    """The rule that refused the call, None when it was allowed."""
    ans = await call(gw, sandbox, tool, args, **headers)
    rule = json.loads(ans.body)["error"]["rule"] if ans.status == 403 else None
    assert receipts(gw)[-1].payload["decision"] == ("BLOCK" if rule else "ALLOW")
    return rule


def policy(env, **tools) -> dict:  # noqa: F811
    p = yaml.safe_load((CONFIG.parent / "../src/cs_demo/guardrails.yaml").read_text())
    for name, over in tools.items():
        p["tools"][name] |= over
    (env["dir"] / "policy.yaml").write_text(yaml.safe_dump(p))
    return {"policy": str(env["dir"] / "policy.yaml")}


@run
async def test_the_user_of_the_token_owns_what_the_policy_checks(env):  # noqa: F811
    gw, _ = make(env, **subject_config(env, **BY_SUB))
    await reset("sub-own")
    mine, other = {"X-Subject-Token": token("C-1001")}, {"X-Subject-Token": token("C-2002")}
    # the tenant is not in the token: the system of record has not said it, so it stays unknown
    assert await refused(gw, "sub-own", "lookup_order", ORDER, **mine) == "answer_tenant"
    assert await refused(gw, "sub-own", "get_refund_policy", **mine) is None
    assert await refused(gw, "sub-own", "execute_refund", REFUND, **mine) == "tenant_boundary"

    gw, _ = make(
        {**env, "dir": env["dir"]},
        **subject_config(env, **BY_SUB, tenant_claim="tenant"),
        spool_dir=str(env["dir"] / "spool2"),
    )
    mine, other = (
        {"X-Subject-Token": token("C-1001", tenant="acme")},
        {"X-Subject-Token": token("C-2002", tenant="acme")},
    )
    await reset("sub-own2")
    for tool, args in (("lookup_order", ORDER), ("get_refund_policy", None), ("execute_refund", REFUND)):
        assert await refused(gw, "sub-own2", tool, args, **mine) is None
    sub = receipts(gw)[-1].payload["sub"]
    assert sub == {
        "end_user": user(gw, "C-1001"),
        "tenant": "acme",
        "verified": True,
        "iss": ISSUER,
        "actor": ACTOR,
        "scope": ["orders:read", "refunds:write"],
        "token_digest": "sha256:" + hashlib.sha256(mine["X-Subject-Token"].encode()).hexdigest(),
    }
    await reset("sub-own3")
    assert await refused(gw, "sub-own3", "lookup_order", ORDER, **other) == "answer_ownership"
    assert await refused(gw, "sub-own3", "execute_refund", REFUND, **other) == "authorization"


@run
async def test_a_token_counts_for_its_own_call_only(env):  # noqa: F811
    gw, _ = make(env, **subject_config(env, **BY_SUB, tenant_claim="tenant"))
    await reset("sub-once")
    mine = {"X-Subject-Token": token(tenant="acme")}
    assert await refused(gw, "sub-once", "lookup_order", ORDER, **mine) is None
    assert await refused(gw, "sub-once", "lookup_order", ORDER) == "authentication"
    assert receipts(gw)[-1].payload["sub"]["verified"] is False


@run
async def test_a_session_has_one_user(env):  # noqa: F811
    gw, _ = make(env, **subject_config(env))
    await reset("sub-two")
    a, b = {"X-Subject-Token": token("ayse")}, {"X-Subject-Token": token("bora")}
    assert await refused(gw, "sub-two", "get_session", **a) is None
    assert await refused(gw, "sub-two", "get_session", **b) == "subject_changed"
    assert receipts(gw)[-1].payload["sub"]["end_user"] == user(gw, "bora")  # who it was asked for
    # a new token of the same user is the same user; another session is another conversation
    assert await refused(gw, "sub-two", "get_session", **{"X-Subject-Token": token("ayse", n=2)}) is None
    await reset("sub-three")
    assert await refused(gw, "sub-three", "get_session", **b) is None


@run
async def test_the_token_and_the_system_of_record_must_agree(env):  # noqa: F811
    gw, _ = make(env, **subject_config(env, **BY_SUB))
    verify = {"customer_id": "C-1001", "code": "4321"}
    other = {"X-Subject-Token": token("C-2002")}
    await reset("sub-c1")  # the token first: the backend then verifies another customer
    assert await refused(gw, "sub-c1", "verify_customer", verify, **other) is None
    assert await refused(gw, "sub-c1", "lookup_order", ORDER, **other) == "subject_conflict"
    assert await refused(gw, "sub-c1", "lookup_order", ORDER) == "subject_conflict"  # nor without it

    await reset("sub-c2")  # the backend first: the token that conflicts leaves the session as it was
    assert await refused(gw, "sub-c2", "verify_customer", verify) is None
    assert await refused(gw, "sub-c2", "lookup_order", ORDER, **other) == "subject_conflict"
    assert await refused(gw, "sub-c2", "lookup_order", ORDER, **{"X-Subject-Token": token()}) is None


@run
async def test_a_tool_can_ask_for_a_verified_user_and_scopes(env):  # noqa: F811
    asked = policy(
        env,
        execute_refund={"subject": "verified", "scopes": ["refunds:write"]},
        find_refund={"scopes": ["x"]},
    )
    gw, backend = make(env, **subject_config(env, **BY_SUB, tenant_claim="tenant"), **asked)
    await reset("sub-scope")
    mine = {"X-Subject-Token": token(tenant="acme")}
    reads = {"X-Subject-Token": token(tenant="acme", scope="orders:read")}
    none = {"X-Subject-Token": token(tenant="acme", scope=None)}
    for tool, args in (("lookup_order", ORDER), ("get_refund_policy", None)):
        assert await refused(gw, "sub-scope", tool, args, **reads) is None
    assert await refused(gw, "sub-scope", "execute_refund", REFUND) == "subject_required"
    assert await refused(gw, "sub-scope", "find_refund", {"idempotency_key": "k"}) == "subject_required"
    assert await refused(gw, "sub-scope", "execute_refund", REFUND, **reads) == "scope_missing"
    assert await refused(gw, "sub-scope", "execute_refund", REFUND, **none) == "scope_missing"
    assert not any(r.url.path == "/tools/refunds" for r in backend.requests)
    assert await refused(gw, "sub-scope", "execute_refund", REFUND, **mine) is None


def test_a_policy_that_asks_for_a_user_nobody_can_verify_does_not_start(env):  # noqa: F811
    with pytest.raises(ConfigError, match="execute_refund"):
        make(env, subject=None, **policy(env, execute_refund={"subject": "verified"}))


def test_the_new_fields_leave_the_digest_of_an_older_policy_alone():
    p = load_policy({"id": "p", "tools": {"pay": {"critical": True}}})
    same = load_policy({"id": "p", "tools": {"pay": {"critical": True, "subject": "any", "scopes": []}}})
    asks = load_policy({"id": "p", "tools": {"pay": {"critical": True, "subject": "verified"}}})
    # as computed before `subject` and `scopes` existed
    body = '{"id":"p","tools":{"pay":{"critical":true}}}'
    assert policy_digest(p) == policy_digest(same) == "sha256:" + hashlib.sha256(body.encode()).hexdigest()
    assert policy_digest(asks) != policy_digest(p)


@run
async def test_without_subject_in_the_config_nothing_changes(env):  # noqa: F811
    gw, _ = make(env, subject=None)
    await reset("sub-off")
    await call(gw, "sub-off", "get_session", **{"X-End-User": "bora", "X-Subject-Token": token()})
    assert receipts(gw)[0].payload["sub"] == {"end_user": user(gw, "bora"), "tenant": None}


# -------------------------------------------------------------------- the token stays here


@run
async def test_the_token_is_written_nowhere_and_sent_nowhere(env, caplog):  # noqa: F811
    caplog.set_level("DEBUG")
    gw, backend = make(env, **subject_config(env))
    await reset("sub-leak")
    good, bad = token("ayse"), token("ayse", aud="other")
    for t in (good, bad):
        ans = await call(gw, "sub-leak", "get_session", **{"X-Subject-Token": t})
        assert t.encode() not in ans.body and t not in str(ans.headers)
    meta = {META_SUBJECT: good, "agentrel/session_id": "sub-leak"}
    await gw.invoke("search_knowledge_base", {"query": "iade"}, {**AUTH, "X-Sandbox-Id": "sub-leak"}, meta)
    secret = [part for t in (good, bad) for part in (t, t.split(".")[2])]
    files = [f.read_bytes() for f in env["dir"].rglob("*") if f.is_file()]
    seen = [str(o.payload) for o in receipts(gw)]
    sent = [str(r.url) + str(dict(r.headers)) + r.content.decode() for r in backend.requests]
    assert files and len(seen) == 3 and sent
    for s in secret:
        assert not any(s in x for x in [*seen, *sent, caplog.text]) and not any(
            s.encode() in f for f in files
        )


@pytest.mark.parametrize("header", ["X-Subject-Token", "x-subject-token"])
def test_the_token_cannot_be_configured_to_go_upstream(env, header):  # noqa: F811
    ups = {"backend": {"url": "http://localhost:1", "forward_headers": [header]}}
    with pytest.raises(ConfigError):
        make(env, upstreams=ups)


@run
async def test_mcp_and_http_decide_alike(env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CS_HELPDESK_CLIENT_SECRET", "helpdesk-test-secret-0123456789")
    gw, _ = make(env, **subject_config(env))
    good, cases = token("ayse"), {"wrong": token("ayse", aud="other"), "changed": token("bora")}
    for i, (first, second) in enumerate(((good, cases["wrong"]), (good, cases["changed"]))):
        rules = []
        for over in ("http", "meta", "header"):
            sid = f"sub-m{i}-{over}"
            await reset(sid)
            got = []
            for t in (first, second):
                if over == "http":
                    a = await call(gw, sid, "get_refund_policy", **{"X-Subject-Token": t})
                    got.append(json.loads(a.body)["error"]["rule"] if a.status == 403 else None)
                    continue
                async with agent(gw, sid, {"X-Subject-Token": t} if over == "header" else None) as c:
                    meta = {META_SUBJECT: t} if over == "meta" else None
                    a = await c.call_tool("get_refund_policy", {}, meta=meta)
                got.append(a.structured_content["error"]["rule"] if a.is_error else None)
            subs = [r.payload["sub"] for r in receipts(gw)[-2:]]
            rules.append((got, subs))
        assert rules[0] == rules[1] == rules[2]
        assert rules[0][0][1] == ("subject_token_invalid", "subject_changed")[i]
        assert rules[0][1][0]["verified"] is True


@run
async def test_two_different_tokens_in_one_call_are_none(env):  # noqa: F811
    gw, _ = make(env, **subject_config(env))
    await reset("sub-2t")
    h = {**AUTH, "X-Session-Id": "sub-2t", "X-Sandbox-Id": "sub-2t", "X-Subject-Token": token("ayse")}
    for given in (token("bora"), 7, ["a"]):
        out = await gw.invoke("get_session", {}, h, {META_SUBJECT: given})
        assert out.refusal["rule"] == "subject_token_invalid"


# -------------------------------------------------------------------- the authorization server's keys


class Keys(httpx.AsyncBaseTransport):
    def __init__(self, *keys):
        self.keys, self.status, self.asked = dict(keys), 200, 0

    async def handle_async_request(self, request):
        self.asked += 1
        jwks = [
            {**json.loads(jwt.algorithms.ECAlgorithm.to_jwk(k.public_key())), "kid": kid}
            for kid, k in self.keys.items()
        ]
        return httpx.Response(self.status, json={"keys": jwks}, request=request)


@run
async def test_the_keys_are_kept_rotated_and_not_trusted_for_ever():
    server, new = Keys(("k1", KEY)), ec.generate_private_key(ec.SECP256R1())
    conf = SubjectTokens(issuer=ISSUER, audience=AUDIENCE, jwks_url="https://login.example.test/jwks")
    v = Verifier(conf, Path, server)
    now = [1000.0]
    v.clock = lambda: now[0]

    async def ok(**kw) -> bool:
        try:
            await v.verify(token(**kw), ACTOR)
        except SubjectRefused:
            return False
        return True

    assert await ok() and await ok() and server.asked == 1  # read once
    now[0] += 40
    server.keys["k2"] = new
    assert await ok(key=new, kid="k2") and server.asked == 2  # a key it does not know: read again
    for _ in range(20):  # but not for each made-up name
        assert not await ok(kid="nope")
    assert server.asked == 2
    now[0] += 400
    server.status = 500  # the server is down: known keys go on for an hour, then nobody is verified
    assert await ok()
    now[0] += 3600
    assert not await ok()
    server.status, server.keys = 200, {"k2": new}
    now[0] += 40
    assert await ok(key=new, kid="k2") and not await ok()  # k1 was withdrawn


@pytest.mark.parametrize(
    "over",
    [
        {"jwks_url": "http://login.example.test/jwks", "jwks_file": None},
        {"jwks_url": "https://login.example.test/jwks"},
        {"jwks_url": "ftp://login.example.test/jwks", "jwks_file": None, "allow_http": True},
        {"jwks_file": None},
        {"jwks_file": "nowhere.json"},
        {"algorithms": ["HS256"]},
        {"algorithms": []},
    ],
)
def test_a_subject_config_that_verifies_nothing_is_refused(env, over):  # noqa: F811
    with pytest.raises(ConfigError):
        make(env, **subject_config(env, **over))


def test_an_agent_without_its_actor_and_a_key_set_without_a_usable_key_are_refused(env):  # noqa: F811
    good = subject_config(env)
    with pytest.raises(ConfigError, match="cs-agent"):
        agents = [{k: v for k, v in good["agents"][0].items() if k != "actor"}]
        make(env, subject=good["subject"], agents=agents)
    weak = rsa.generate_private_key(65537, 1024).public_key()  # noqa: S505 - weak on purpose
    for keys in (
        [],
        [{"kty": "oct", "k": "c2VjcmV0", "kid": "k1"}],
        [json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(weak))],
    ):
        (env["dir"] / "jwks.json").write_text(json.dumps({"keys": keys}))
        with pytest.raises(ConfigError, match="jwks_file"):
            make(env, **good)


# -------------------------------------------------------------------- rights handed on (stage 2)

SHIPPING, CARRIER = "agent://shipping-agent", "agent://carrier-agent"


def handed(*actors, **claims) -> dict:
    """A token for the first agent, which had its rights from the next one, and so on."""
    act = None
    for a in reversed(actors):
        act = {"sub": a, **({"act": act} if act else {})}
    return {"X-Subject-Token": token(act=act, **claims)}


def with_delegates(env, *names, **over) -> dict:  # noqa: F811
    cfg = subject_config(env, **over)
    cfg["agents"][0]["delegates"] = list(names)
    return cfg


@run
async def test_a_chain_that_may_only_read_cannot_refund_and_the_receipt_says_why(env):  # noqa: F811
    asked = policy(env, execute_refund={"subject": "verified", "scopes": ["refunds:write"]})
    gw, backend = make(env, **with_delegates(env, SHIPPING, **BY_SUB, tenant_claim="tenant"), **asked)
    await reset("sub-chain")
    main = handed(ACTOR, tenant="acme", scope="orders:read")
    below = handed(SHIPPING, ACTOR, tenant="acme", scope="orders:read")
    for tool, args in (("lookup_order", ORDER), ("get_refund_policy", None)):
        assert await refused(gw, "sub-chain", tool, args, **main) is None
    assert await refused(gw, "sub-chain", "track_shipment", ORDER, **below) is None
    assert await refused(gw, "sub-chain", "execute_refund", REFUND, **below) == "scope_missing"
    assert not any(r.url.path == "/tools/refunds" for r in backend.requests)
    first, *_, last = [r.payload for r in receipts(gw)]
    assert "refunds:write" in last["reason"]
    assert last["sub"]["actor"] == SHIPPING and last["sub"]["delegation"] == [ACTOR]
    assert last["sub"]["scope"] == ["orders:read"]
    assert last["sub"]["end_user"] == first["sub"]["end_user"]  # the same user, all the way down
    assert "delegation" not in first["sub"]


@run
async def test_only_the_agent_that_calls_counts_for_access(env):  # noqa: F811
    """RFC 8693, section 4.1: the agents further in are a record, whoever they are."""
    gw, _ = make(env, **with_delegates(env, SHIPPING))
    await reset("sub-in")
    ok = handed(SHIPPING, "agent://somebody-else", ACTOR)
    assert await refused(gw, "sub-in", "get_session", **ok) is None
    assert receipts(gw)[-1].payload["sub"]["delegation"] == ["agent://somebody-else", ACTOR]
    for other in (handed(CARRIER, ACTOR), handed(CARRIER, SHIPPING, ACTOR), handed(CARRIER)):
        assert await refused(gw, "sub-in", "get_session", **other) == "subject_actor_mismatch"
    # a sub-agent that is not configured is another agent
    gw, _ = make(env, **subject_config(env), spool_dir=str(env["dir"] / "spool2"))
    assert await refused(gw, "sub-in", "get_session", **handed(SHIPPING, ACTOR)) == "subject_actor_mismatch"


@pytest.mark.parametrize(
    "act",
    [
        {"sub": ACTOR, "act": "agent://x"},
        {"sub": ACTOR, "act": {}},
        {"sub": ACTOR, "act": {"sub": 7}},
        {"sub": ACTOR, "act": {"sub": ""}},
        {"sub": ACTOR, "act": {"sub": "a" * 257}},
        {"sub": ACTOR, "act": {"sub": "agent://x", "act": []}},
    ],
)
@run
async def test_a_chain_that_cannot_be_read_is_refused(env, act):  # noqa: F811
    gw, backend = make(env, **subject_config(env))
    await reset("sub-odd")
    assert await refused(gw, "sub-odd", "get_session", **{"X-Subject-Token": token(act=act)}) == (
        "subject_token_invalid"
    )
    assert backend.requests == []


@run
async def test_a_chain_has_an_end(env):  # noqa: F811
    gw, _ = make(env, **subject_config(env))
    await reset("sub-long")
    before = [f"agent://a{i}" for i in range(9)]
    assert await refused(gw, "sub-long", "get_session", **handed(ACTOR, *before[:8])) is None
    assert receipts(gw)[-1].payload["sub"]["delegation"] == before[:8]
    assert await refused(gw, "sub-long", "get_session", **handed(ACTOR, *before)) == "subject_token_invalid"


# -------------------------------------------------------------------- the receipt


@pytest.mark.parametrize(
    "sub",
    [
        {"verified": True},
        {"verified": True, "end_user": "u", "iss": "i", "actor": "a", "scope": []},
        {"verified": False, "end_user": "u", "iss": "i"},
        {"end_user": "u", "token_digest": "sha256:" + "0" * 64},
        {"verified": False, "end_user": "u", "delegation": ["agent://a"]},
        {"end_user": "u", "delegation": ["agent://a"]},
        {"verified": False, "end_user": "u", "proof_key": "k"},
    ],
)
def test_a_receipt_cannot_half_verify_a_user(sub):
    with pytest.raises(ValueError):
        rc.Subject.model_validate(sub)


def test_an_older_receipt_says_nothing_about_the_user():
    assert rc.Subject.model_validate({"end_user": "u", "tenant": "t"}).verified is None


@run
async def test_an_algorithm_the_config_leaves_out_is_refused_before_the_key_is_tried(env):  # noqa: F811
    """The key would refuse this one too: here so that it does not have to be relied on."""
    gw, _ = make(env, **subject_config(env, algorithms=["RS256"]))
    await reset("sub-why")
    await call(gw, "sub-why", "get_session", **{"X-Subject-Token": token()})
    assert "an algorithm that is not accepted" in receipts(gw)[0].payload["reason"]


@run
async def test_another_tenant_than_the_system_of_record_knows_is_a_conflict(env):  # noqa: F811
    gw, _ = make(env, **subject_config(env, tenant_claim="tenant"))
    await reset("sub-tenant")
    assert (
        await refused(gw, "sub-tenant", "verify_customer", {"customer_id": "C-1001", "code": "4321"}) is None
    )
    other = {"X-Subject-Token": token(tenant="globex")}
    assert await refused(gw, "sub-tenant", "lookup_order", ORDER, **other) == "subject_conflict"
    mine = {"X-Subject-Token": token(tenant="acme")}
    assert await refused(gw, "sub-tenant", "lookup_order", ORDER, **mine) is None
