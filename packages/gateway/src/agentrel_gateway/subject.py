"""Who a call is made for (ADR-0034): the user an authorization server names in a signed token.

The gateway issues no tokens. The application exchanges its user's token for one made for this gateway
(RFC 8693): `sub` is the user, `act.sub` the agent, `aud` the gateway. It is verified here and goes no
further: not upstream, not into a log, and into the receipt only as a digest.
"""

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from agentrel_gateway.config import ConfigError, SubjectTokens
from agentrel_gateway.proof import BadProof, ProofChecker

log = logging.getLogger("agentrel_gateway")
MAX_TOKEN_CHARS = 8192
MAX_JWKS_BYTES = 256 * 1024
MAX_SCOPES = 64
MAX_DELEGATION = 8
LEEWAY_S = 10
REFRESH_S = 300  # keys are read again after this long,
STALE_S = 3600  # and still used up to this age when they cannot be
MISS_S = 30  # a key id nobody knows makes the keys be read again, at most this often
PRIVATE = {"d", "p", "q", "dp", "dq", "qi", "oth", "k"}


class SubjectRefused(Exception):
    """The token does not say who the call is for. `code` is the rule in the receipt."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Subject:
    iss: str
    sub: str
    actor: str  # the agent that calls
    scope: tuple[str, ...]
    digest: str
    principal: dict[str, str] = field(default_factory=dict)  # what the policy's ownership rules read
    tenant: str | None = None
    delegation: tuple[str, ...] = ()  # who the actor had its rights from, the nearest first
    key: str | None = None  # the thumbprint of the key that the caller proved to hold


def _load(raw: bytes) -> list[tuple[str | None, jwt.PyJWK]]:
    """The signature keys of a JWK set: public, asymmetric, and strong enough to mean something."""
    data = json.loads(raw)
    entries = data.get("keys") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ValueError("not a JWK set")
    keys: list[tuple[str | None, jwt.PyJWK]] = []
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("kty") not in ("EC", "RSA", "OKP"):
            continue
        if entry.get("use", "sig") != "sig":
            continue
        try:
            key = jwt.PyJWK({k: v for k, v in entry.items() if k not in PRIVATE})
        except (jwt.PyJWTError, ValueError):
            continue  # a key of a kind this gateway does not know
        if isinstance(key.key, rsa.RSAPublicKey) and key.key.key_size < 2048:
            continue
        keys.append((entry.get("kid"), key))
    if not keys:
        raise ValueError("no usable signature key in the JWK set")
    return keys


class Verifier:
    def __init__(
        self,
        config: SubjectTokens,
        path: Callable[[str], Path],
        transport: httpx.AsyncBaseTransport | None = None,
        proofs: ProofChecker | None = None,
    ):
        self.config, self.transport, self.proofs = config, transport, proofs
        self.file = path(config.jwks_file) if config.jwks_file else None
        self.clock = time.monotonic
        self.keys: list[tuple[str | None, jwt.PyJWK]] = []
        self.read_at = self.tried_at = float("-inf")
        self.lock = asyncio.Lock()
        if self.file is not None:
            try:
                self.keys, self.read_at = _load(self.file.read_bytes()), self.clock()
            except (OSError, ValueError) as exc:
                raise ConfigError(f"subject.jwks_file: {exc}") from exc

    async def _fetch(self) -> bytes:
        if self.file is not None:
            return await asyncio.to_thread(self.file.read_bytes)
        assert self.config.jwks_url is not None
        async with (
            httpx.AsyncClient(timeout=5, transport=self.transport, follow_redirects=False) as c,
            c.stream("GET", self.config.jwks_url) as r,
        ):
            if r.status_code != 200:
                raise ValueError(f"HTTP {r.status_code}")
            body = b""
            async for chunk in r.aiter_bytes():
                body += chunk
                if len(body) > MAX_JWKS_BYTES:
                    raise ValueError("the JWK set is too large")
            return body

    def _find(self, kid: Any) -> jwt.PyJWK | None:
        if self.clock() - self.read_at > STALE_S:
            return None
        if kid is None:  # a token that names no key is taken only when there is one to choose
            return self.keys[0][1] if len(self.keys) == 1 else None
        return next((key for name, key in self.keys if name == kid), None)

    async def _key(self, kid: Any) -> jwt.PyJWK:
        key = self._find(kid)
        now = self.clock()
        if key is not None and now - self.read_at <= REFRESH_S:
            return key
        async with self.lock:
            if self.clock() - self.tried_at > MISS_S:
                self.tried_at = self.clock()
                try:
                    self.keys, self.read_at = _load(await self._fetch()), self.clock()
                except (OSError, ValueError, httpx.HTTPError) as exc:
                    log.warning("the authorization server's keys were not read: %s", type(exc).__name__)
            key = self._find(kid)
        if key is None:
            raise SubjectRefused("subject_token_invalid", "no known key signed the token")
        return key

    async def verify(self, token: str, *actors: str, proof: Any = None, path: str = "") -> Subject:
        """`actors`: the names the calling credential may act under. `proof`: that the caller holds the
        token's key; `path`: where on this gateway the call came in."""

        def bad(why: str) -> SubjectRefused:
            return SubjectRefused("subject_token_invalid", why)

        if len(token) > MAX_TOKEN_CHARS:
            raise bad("the token is too long")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise bad("not a signed JWT") from exc
        alg = header.get("alg")
        if alg not in self.config.algorithms:
            raise bad("the token is signed with an algorithm that is not accepted")
        key = await self._key(header.get("kid"))
        if key.algorithm_name != alg:
            raise bad("the token's algorithm is not its key's")
        try:
            claims = jwt.decode(
                token,
                key=key.key,
                algorithms=[alg],
                audience=self.config.audience,
                issuer=self.config.issuer,
                leeway=LEEWAY_S,
                options={"require": ["exp", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError as exc:
            raise bad(_WHY.get(type(exc), "the token does not verify")) from exc
        sub = claims["sub"]
        if not isinstance(sub, str) or not sub:
            raise bad("the token names no user")
        actor, earlier = _actors(claims.get("act"), bad)
        if actor not in actors:
            raise SubjectRefused("subject_actor_mismatch", "the token was issued to another agent")
        # last: a proof counts once, and a token that is refused anyway should not use it up
        key_id = await self._holder(token, claims.get("cnf"), proof, path)
        return Subject(
            iss=self.config.issuer,
            sub=sub,
            actor=actor,
            scope=_scopes(claims.get("scope"), bad),
            digest="sha256:" + hashlib.sha256(token.encode()).hexdigest(),
            principal={k: _claim(claims, c, bad) for k, c in self.config.principal.items()},
            tenant=_claim(claims, self.config.tenant_claim, bad) if self.config.tenant_claim else None,
            delegation=tuple(earlier),
            key=key_id,
        )

    async def _holder(self, token: str, cnf: Any, proof: Any, path: str) -> str | None:
        """The key the caller proved to hold. A token that says it is bound is never taken without."""

        def bad(why: str) -> SubjectRefused:
            return SubjectRefused("subject_proof_invalid", why)

        if cnf is None:
            if self.proofs is not None and self.proofs.config.required:
                raise bad("the token is not bound to a key, and this gateway takes only bound ones")
            return None
        bound_to = cnf.get("jkt") if isinstance(cnf, dict) and len(cnf) == 1 else None
        if not isinstance(bound_to, str):
            raise bad("the token is bound in a way this gateway cannot check")
        if self.proofs is None:
            raise bad("the token is bound to a key, and this gateway is not configured to check it")
        if proof is None:
            raise SubjectRefused("subject_proof_required", "the token needs a proof from the key it is for")
        if not isinstance(proof, str):
            raise bad("the proof is no text")
        try:
            await self.proofs.check(proof, token, bound_to, path)
        except BadProof as exc:
            raise bad(str(exc)) from exc
        return bound_to


_WHY: dict[type, str] = {
    jwt.ExpiredSignatureError: "the token has expired",
    jwt.ImmatureSignatureError: "the token is not valid yet",
    jwt.InvalidIssuedAtError: "the token is not valid yet",
    jwt.InvalidAudienceError: "the token is for another audience",
    jwt.InvalidIssuerError: "the token is from another issuer",
    jwt.InvalidSignatureError: "the token's signature does not verify",
}


def _actors(act: Any, bad: Callable[[str], SubjectRefused]) -> tuple[str | None, list[str]]:
    """The agent the token was issued to, then the ones it had its rights from (nested `act`).
    RFC 8693, section 4.1: only the first counts for access. The others are a record."""
    if not isinstance(act, dict):
        return None, []
    first = act.get("sub")
    earlier: list[str] = []
    while (act := act.get("act")) is not None:
        sub = act.get("sub") if isinstance(act, dict) else None
        if not isinstance(sub, str) or not 0 < len(sub) <= 256:
            raise bad("the token's chain of agents cannot be read")
        if len(earlier) == MAX_DELEGATION:
            raise bad(f"the token names more than {MAX_DELEGATION} agents before this one")
        earlier.append(sub)
    return first if isinstance(first, str) else None, earlier


def _claim(claims: Mapping[str, Any], name: str, bad: Callable[[str], SubjectRefused]) -> str:
    v = claims.get(name)
    if isinstance(v, bool) or not isinstance(v, str | int) or v == "":
        raise bad(f"the token has no usable {name!r} claim")
    if len(str(v)) > 256:
        raise bad(f"the token's {name!r} claim is too long")
    return str(v)


def _scopes(raw: Any, bad: Callable[[str], SubjectRefused]) -> tuple[str, ...]:
    """`scope` as RFC 8693 writes it (names with spaces between), or as a list; none is none."""
    if raw is None:
        return ()
    names = raw.split() if isinstance(raw, str) else raw
    if not isinstance(names, list) or not all(isinstance(n, str) and 0 < len(n) <= 128 for n in names):
        raise bad("the token's scope cannot be read")
    if len(names) > MAX_SCOPES:
        raise bad(f"the token has more than {MAX_SCOPES} scopes")
    return tuple(sorted(set(names)))
