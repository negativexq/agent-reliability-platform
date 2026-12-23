"""RFC 9449 at the gateway: a token made for a key counts only from whoever holds the key, for one call.
The proofs are made here with PyJWT, as the guide shows, and not with the gateway's own code."""

import base64
import hashlib
import json
import os
import time
import uuid

import jwt
import pytest
from agentrel_gateway import proof as pf
from agentrel_gateway.config import ConfigError
from agentrel_gateway.service import META_PROOF, META_SUBJECT
from agentrel_guardrails import receipts as rc
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa

from tests.unit.test_gateway import AUTH, call, env, make, receipts, reset, run  # noqa: F401
from tests.unit.test_gateway_mcp import agent
from tests.unit.test_gateway_subject import subject_config, token

URL = "https://gateway.example"
MINE = ec.generate_private_key(ec.SECP256R1())
PROOF = {"proof": {"url": URL}}


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def public(key=MINE) -> dict:
    algorithm = {
        ec.EllipticCurvePrivateKey: jwt.algorithms.ECAlgorithm,
        rsa.RSAPrivateKey: jwt.algorithms.RSAAlgorithm,
        ed25519.Ed25519PrivateKey: jwt.algorithms.OKPAlgorithm,
    }
    kind = next(a for k, a in algorithm.items() if isinstance(key, k))
    jwk = json.loads(kind.to_jwk(key.public_key()))
    return {k: v for k, v in jwk.items() if k in ("kty", "crv", "x", "y", "n", "e")}


def jkt(key=MINE) -> str:
    return b64(
        hashlib.sha256(json.dumps(public(key), sort_keys=True, separators=(",", ":")).encode()).digest()
    )


def bound(key=MINE, **claims) -> str:
    return token("ayse", **{"cnf": {"jkt": jkt(key)}, **claims})


def proof(tok, tool="get_session", key=MINE, alg="ES256", head=None, **over) -> str:
    claims = {
        "jti": str(uuid.uuid4()),
        "htm": "POST",
        "htu": f"{URL}/tools/{tool}",
        "iat": int(time.time()),
        "ath": b64(hashlib.sha256(tok.encode()).digest()),
        **over,
    }
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, alg, headers={"typ": "dpop+jwt", "jwk": public(key), **(head or {})})


async def rule(gw, sid, tok, dpop=None, tool="get_session") -> str | None:
    headers = {"X-Subject-Token": tok} | ({"DPoP": dpop} if dpop is not None else {})
    a = await call(gw, sid, tool, **headers)
    return json.loads(a.body)["error"]["rule"] if a.status == 403 else None


@run
async def test_the_holder_of_the_key_is_let_through_and_the_receipt_names_the_key(env):  # noqa: F811
    gw, _ = make(env, **subject_config(env, **PROOF))
    await reset("pop-ok")
    tok = bound()
    assert await rule(gw, "pop-ok", tok, proof(tok)) is None
    sub = receipts(gw)[-1].payload["sub"]
    assert sub["verified"] is True and sub["proof_key"] == jkt()


@run
async def test_a_stolen_token_is_worth_nothing_without_its_key(env):  # noqa: F811
    gw, backend = make(env, **subject_config(env, **PROOF))
    await reset("pop-stolen")
    tok, thief = bound(), ec.generate_private_key(ec.SECP256R1())
    assert await rule(gw, "pop-stolen", tok) == "subject_proof_required"
    assert await rule(gw, "pop-stolen", tok, proof(tok, key=thief)) == "subject_proof_invalid"
    assert backend.requests == []
    for r in receipts(gw):
        assert r.payload["decision"] == "BLOCK" and r.payload["sub"]["verified"] is False


@run
async def test_a_proof_counts_once_and_a_restart_does_not_forget_it(env):  # noqa: F811
    over = subject_config(env, **PROOF)
    gw, _ = make(env, **over)
    await reset("pop-once")
    tok = bound()
    first, ahead = proof(tok), proof(tok, iat=int(time.time()) + 8)  # a clock that is ahead
    assert await rule(gw, "pop-once", tok, first) is None
    assert await rule(gw, "pop-once", tok, ahead) is None
    for _ in range(2):
        for used in (first, ahead):
            assert await rule(gw, "pop-once", tok, used) == "subject_proof_invalid"
            assert "used before" in receipts(gw)[-1].payload["reason"]
        gw, _ = make(env, **over)
    assert await rule(gw, "pop-once", tok, proof(tok)) is None
    # an id is used up for its own key: another agent cannot use up ids it guesses
    other = ec.generate_private_key(ec.SECP256R1())
    theirs = bound(other)
    assert await rule(gw, "pop-once", tok, proof(tok, jti="same")) is None
    assert await rule(gw, "pop-once", theirs, proof(theirs, key=other, jti="same")) is None


@run
async def test_a_proof_that_was_refused_or_came_with_a_bad_token_is_not_used_up(env):  # noqa: F811
    gw, _ = make(env, **subject_config(env, **PROOF))
    await reset("pop-kept")
    other = bound(act={"sub": "agent://other"})
    assert await rule(gw, "pop-kept", other, proof(other)) == "subject_actor_mismatch"
    tok = bound()
    p = proof(tok)
    assert await rule(gw, "pop-kept", tok, p, tool="get_refund_policy") == "subject_proof_invalid"
    assert not list((env["dir"] / "spool" / "proofs").iterdir())
    assert await rule(gw, "pop-kept", tok, p) is None


def _private(tok) -> str:
    return proof(tok, head={"jwk": json.loads(jwt.algorithms.ECAlgorithm.to_jwk(MINE))})


def _signed_by_another(tok) -> str:
    """The right public key in the header, another one's signature."""
    return proof(tok, key=ec.generate_private_key(ec.SECP256R1()), head={"jwk": public()})


BAD = {
    "not a JWT": (lambda t: "x", "not a signed JWT"),
    "too long": (lambda t: proof(t, pad="x" * 4100), "too long"),
    "another type": (lambda t: proof(t, head={"typ": "JWT"}), "another type"),
    "a secret for a signature": (
        lambda t: proof(t, key=MINE, head={}, alg="ES256")[:-8] + "AAAAAAAA",
        "not verify",
    ),
    "hs256": (
        lambda t: jwt.encode({}, "x" * 32, "HS256", headers={"typ": "dpop+jwt", "jwk": public()}),
        "algorithm",
    ),
    "no key": (lambda t: proof(t, head={"jwk": None}), "no public key"),
    "its private key": (_private, "no public key"),
    "a strange key": (lambda t: proof(t, head={"jwk": {"kty": "oct"}}), "does not know"),
    "half a key": (lambda t: proof(t, head={"jwk": {"kty": "EC", "crv": "P-256"}}), "does not know"),
    "another's signature": (_signed_by_another, "does not verify"),
    "another token": (lambda t: proof(bound(jti="x")), "another token"),
    "no token": (lambda t: proof(t, ath=None), "does not verify"),
    "another tool": (lambda t: proof(t, tool="execute_refund"), "another address"),
    "another host": (lambda t: proof(t, htu="https://evil.example/tools/get_session"), "another address"),
    "another scheme": (lambda t: proof(t, htu="http://gateway.example/tools/get_session"), "another address"),
    "another scheme on the port": (
        lambda t: proof(t, htu="http://gateway.example:443/tools/get_session"),
        "another address",
    ),
    "another port": (lambda t: proof(t, htu=f"{URL}:444/tools/get_session"), "another address"),
    "no address": (lambda t: proof(t, htu="https://gateway.example:x/"), "another address"),
    "a number": (lambda t: proof(t, htu=1), "another address"),
    "another method": (lambda t: proof(t, htm="GET"), "another address"),
    "old": (lambda t: proof(t, iat=int(time.time()) - 65), "not made now"),
    "from later": (lambda t: proof(t, iat=int(time.time()) + 20), "not made now"),
    "no moment": (lambda t: proof(t, iat=float("nan")), "not made now"),
    "a word for a time": (lambda t: proof(t, iat="now"), "when it was made"),
    "true for a time": (lambda t: proof(t, iat=True), "when it was made"),
    "expired": (lambda t: proof(t, exp=int(time.time()) - 60), "does not verify"),
    "an empty id": (lambda t: proof(t, jti=""), "no usable id"),
    "a long id": (lambda t: proof(t, jti="j" * 257), "no usable id"),
    "no id": (lambda t: proof(t, jti=None), "does not verify"),
}


@pytest.mark.parametrize("name", BAD)
@run
async def test_a_proof_that_does_not_hold_is_refused(env, name):  # noqa: F811
    gw, backend = make(env, **subject_config(env, **PROOF))
    await reset("pop-bad")
    tok = bound()
    make_proof, why = BAD[name]
    assert await rule(gw, "pop-bad", tok, make_proof(tok)) == "subject_proof_invalid"
    assert why in receipts(gw)[-1].payload["reason"] and backend.requests == []


@run
async def test_addresses_are_compared_as_addresses(env):  # noqa: F811
    gw, _ = make(env, **subject_config(env, proof={"url": f"{URL}/agents/"}))
    await reset("pop-url")
    tok = bound()
    for same in (
        "https://GATEWAY.example:443/agents/tools/get%5Fsession",
        f"{URL}/agents/tools/get_session?a=1#b",
    ):
        assert await rule(gw, "pop-url", tok, proof(tok, htu=same)) is None
    assert await rule(gw, "pop-url", tok, proof(tok)) == "subject_proof_invalid"


@pytest.mark.parametrize(
    "cnf", [{}, "x", {"jkt": 1}, {"x5t#S256": "x"}, {"jkt": jkt(), "x5t#S256": "x"}], ids=str
)
@run
async def test_a_binding_that_cannot_be_checked_is_not_ignored(env, cnf):  # noqa: F811
    gw, _ = make(env, **subject_config(env, proof={"url": URL, "required": False}))
    await reset("pop-cnf")
    tok = bound(cnf=cnf)
    assert await rule(gw, "pop-cnf", tok, proof(tok)) == "subject_proof_invalid"
    assert await rule(gw, "pop-cnf", tok) == "subject_proof_invalid"  # no proof would help


@run
async def test_what_the_config_asks_for(env):  # noqa: F811
    await reset("pop-conf")
    tok, plain = bound(), token("ayse")
    # nothing configured: a bound token is not taken as if it were a plain one
    gw, _ = make(env, **subject_config(env))
    assert await rule(gw, "pop-conf", tok, proof(tok)) == "subject_proof_invalid"
    assert await rule(gw, "pop-conf", plain) is None
    assert "proof_key" not in receipts(gw)[-1].payload["sub"]
    gw, _ = make(env, **subject_config(env, **PROOF))
    assert await rule(gw, "pop-conf", plain) == "subject_proof_invalid"
    assert await rule(gw, "pop-conf", plain, proof(plain)) == "subject_proof_invalid"
    # while the authorization server is changed: both, and a bound one still needs its proof
    gw, _ = make(env, **subject_config(env, proof={"url": URL, "required": False}))
    assert await rule(gw, "pop-conf", plain) is None
    assert await rule(gw, "pop-conf", tok) == "subject_proof_required"


@pytest.mark.parametrize(
    "url", ["gateway.example", "ftp://gateway.example", f"{URL}?a=1", f"{URL}#a", "https://"]
)
def test_the_gateways_address_must_be_one(env, url):  # noqa: F811
    with pytest.raises(ConfigError):
        make(env, **subject_config(env, proof={"url": url}))


@run
async def test_rsa_and_ed25519_keys_work_and_a_short_rsa_key_does_not(env):  # noqa: F811
    gw, _ = make(env, **subject_config(env, **PROOF))
    await reset("pop-keys")
    good, short = (rsa.generate_private_key(65537, n) for n in (2048, 1024))
    for key, alg, want in (
        (good, "RS256", None),
        (ed25519.Ed25519PrivateKey.generate(), "EdDSA", None),
        (short, "RS256", "subject_proof_invalid"),
    ):
        tok = bound(key)
        assert await rule(gw, "pop-keys", tok, proof(tok, key=key, alg=alg)) == want


def test_the_thumbprint_is_the_one_of_the_rfc():
    """The example in RFC 7638, section 3.1."""
    n = (
        "0vx7agoebGcQSuuPiLJXZptN9nndrQmbXEps2aiAFbWhM78LhWx4cbbfAAtVT86zwu1RK7aPFFxuhDR1L6tSoc_BJECPebWKRXjBZCi"
        "FV4n3oknjhMstn64tZ_2W-5JsGY4Hc5n9yBXArwl93lqt7_RN5w6Cf0h4QyQ5v-65YGjQR0_FDW2QvzqY368QQMicAtaSqzs8KJZgn"
        "Yb9c7d0zgdAZHzu6qMQvRL5hajrn1n91CbOpbISD08qNLyrdkt-bFTWhAI4vMQFh6WeZu0fM4lFd2NcRwr3XPksINHaQ-G_xBniIqbw0"
        "Ls1jF44-csFCur-kEgU8awapJzKnqDKgw"
    )
    jwk = {"kty": "RSA", "n": n, "e": "AQAB", "alg": "RS256", "kid": "2011-04-29"}
    assert pf.thumbprint(jwk) == "NzbLsXh8uDCcd-6MNwXF4W_7noWXFZAfHkxZsRGC9Xs"


@run
async def test_over_mcp_the_proof_is_for_the_mcp_address(env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CS_HELPDESK_CLIENT_SECRET", "helpdesk-test-secret-0123456789")
    gw, _ = make(env, **subject_config(env, principal={"customer_id": "sub"}, **PROOF))
    await reset("pop-mcp")
    tok = bound()

    async def ask(dpop) -> str | None:
        async with agent(gw, "pop-mcp") as c:
            a = await c.call_tool("get_refund_policy", {}, meta={META_SUBJECT: tok, META_PROOF: dpop})
        return a.structured_content["error"]["rule"] if a.is_error else None

    p = proof(tok, htu=f"{URL}/mcp")
    assert await ask(p) is None
    assert await ask(p) == "subject_proof_invalid"
    assert await ask(proof(tok, tool="get_refund_policy")) == "subject_proof_invalid"
    assert await ask(7) == "subject_proof_invalid"
    # the header does as well, for a client that puts it there
    head = {
        **AUTH,
        "X-Session-Id": "pop-mcp",
        "X-Sandbox-Id": "pop-mcp",
        "DPoP": proof(tok, htu=f"{URL}/mcp"),
    }
    out = await gw.invoke("get_refund_policy", {}, head, {META_SUBJECT: tok})
    assert out.http().status == 200


@run
async def test_used_proofs_are_kept_as_long_as_they_could_count_and_no_longer(env):  # noqa: F811
    over = subject_config(env, **PROOF)
    gw, _ = make(env, **over)
    await reset("pop-clean")
    folder, tok = env["dir"] / "spool" / "proofs", bound()
    assert await rule(gw, "pop-clean", tok, proof(tok)) is None
    (first,) = folder.iterdir()
    checker, now = gw.subjects.proofs, time.time()
    checker._once("b")
    checker.clock = lambda: now + 305  # one made by a clock that is ahead, under the longest max_age_s
    checker._once("c")
    assert {f.name for f in folder.iterdir()} == {first.name, "b", "c"}
    checker.clock = lambda: now + 320
    checker._once("d")
    assert {f.name for f in folder.iterdir()} == {"c", "d"}
    os.utime(folder / "c", (now - 400, now - 400))  # a restart takes over what an earlier process left
    gw, _ = make(env, **over)
    gw.subjects.proofs._once("e")
    assert {f.name for f in folder.iterdir()} == {"d", "e"}


@run
async def test_a_proof_that_cannot_be_recorded_does_not_count(env, monkeypatch):  # noqa: F811
    gw, _ = make(env, **subject_config(env, **PROOF))
    await reset("pop-disk")
    tok, folder = bound(), env["dir"] / "spool" / "proofs"
    folder.chmod(0o500)
    try:
        assert await rule(gw, "pop-disk", tok, proof(tok)) == "subject_proof_invalid"
    finally:
        folder.chmod(0o700)
    monkeypatch.setattr(pf, "MAX_REMEMBERED", 1)
    assert await rule(gw, "pop-disk", tok, proof(tok)) is None
    assert await rule(gw, "pop-disk", tok, proof(tok)) == "subject_proof_invalid"
    assert "too many" in receipts(gw)[-1].payload["reason"]


@run
async def test_the_proof_is_written_nowhere_and_sent_nowhere(env, caplog):  # noqa: F811
    caplog.set_level("DEBUG")
    gw, backend = make(env, **subject_config(env, **PROOF))
    await reset("pop-leak")
    tok = bound()
    p = proof(tok)
    assert await rule(gw, "pop-leak", tok, p) is None
    sent = [str(r.url) + str(dict(r.headers)) + r.content.decode() for r in backend.requests]
    files = [f.read_text(errors="replace") for f in env["dir"].rglob("*") if f.is_file()]
    assert sent and not any(p in x or p.split(".")[2] in x for x in [*sent, *files, caplog.text])
    ups = {"backend": {"url": "http://localhost:1", "forward_headers": ["DPoP"]}}
    with pytest.raises(ConfigError):
        make(env, upstreams=ups)


def test_a_receipt_names_a_proved_key_only_with_a_verified_user():
    sub = {"end_user": "u", "iss": "i", "actor": "a", "scope": [], "token_digest": "sha256:" + "0" * 64}
    assert rc.Subject.model_validate({**sub, "verified": True, "proof_key": "k"}).proof_key == "k"
    assert rc.Subject.model_validate({**sub, "verified": True}).proof_key is None
