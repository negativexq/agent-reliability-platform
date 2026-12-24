"""That whoever sends a token also holds the key it was made for (RFC 9449, DPoP; ADR-0034).

The authorization server puts the thumbprint of the agent's public key into the token (`cnf.jkt`). With each
call the agent sends a small JWT signed with the private key: for this address, for this token, made now, and
used once. A token copied from a log or a trace is then worth nothing.
"""

import base64
import contextlib
import hashlib
import heapq
import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from agentrel_gateway.config import MAX_PROOF_AGE_S, KeyProof

if TYPE_CHECKING:
    from agentrel_gateway.shared_db import SharedDb

MAX_PROOF_CHARS = 4096
MAX_REMEMBERED = 100_000
LEEWAY_S = 10  # the agent's clock may be this much ahead
# a used proof is remembered for as long as any configuration would take it
REMEMBER_S = MAX_PROOF_AGE_S + LEEWAY_S
PRIVATE = {"d", "p", "q", "dp", "dq", "qi", "oth", "k"}
# RFC 7638: exactly these members, in this order, make a key's thumbprint
MEMBERS = {"EC": ("crv", "kty", "x", "y"), "OKP": ("crv", "kty", "x"), "RSA": ("e", "kty", "n")}


class BadProof(ValueError):
    pass


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def thumbprint(jwk: dict[str, Any]) -> str:
    members = MEMBERS.get(str(jwk.get("kty")))
    if members is None or not all(isinstance(jwk.get(m), str) for m in members):
        raise BadProof("the proof's key is of a kind this gateway does not know")
    doc = json.dumps({m: jwk[m] for m in members}, separators=(",", ":"), ensure_ascii=False)
    return _b64(hashlib.sha256(doc.encode()).digest())


def _address(url: str) -> tuple[str, str, int | None, str]:
    u = urlsplit(url)  # without the query and the fragment, as RFC 9449 says
    return u.scheme, u.hostname or "", u.port or {"https": 443, "http": 80}.get(u.scheme), unquote(u.path)


class ProofChecker:
    """Used proofs are empty files in `folder`, so that a restart does not let one be used again, or rows in
    the database that the gateways share."""

    def __init__(self, config: KeyProof, algorithms: list[str], folder: Path, db: "SharedDb | None" = None):
        self.ends: list[tuple[float, str]]
        self.config, self.algorithms, self.folder, self.db = config, algorithms, folder, db
        self.clock: Callable[[], float] = time.time
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.ends = []
        for f in folder.iterdir():
            with contextlib.suppress(FileNotFoundError):  # another gateway cleans the folder up too
                self.ends.append((f.stat().st_mtime + REMEMBER_S, f.name))
        heapq.heapify(self.ends)

    async def check(self, proof: str, token: str, bound_to: str, path: str) -> None:
        """Raises BadProof unless `proof` is for this token, this address and this moment, and new."""
        if len(proof) > MAX_PROOF_CHARS:
            raise BadProof("the proof is too long")
        try:
            header = jwt.get_unverified_header(proof)
        except jwt.PyJWTError as exc:
            raise BadProof("the proof is not a signed JWT") from exc
        alg, jwk = header.get("alg"), header.get("jwk")
        if header.get("typ") != "dpop+jwt":
            raise BadProof("the proof is a JWT of another type")
        if alg not in self.algorithms:
            raise BadProof("the proof is signed with an algorithm that is not accepted")
        if not isinstance(jwk, dict) or PRIVATE & jwk.keys():
            raise BadProof("the proof has no public key")
        if thumbprint(jwk) != bound_to:
            raise BadProof("the token was made for another key")
        try:
            key = jwt.PyJWK(jwk, algorithm=alg)
            if isinstance(key.key, rsa.RSAPublicKey) and key.key.key_size < 2048:
                raise BadProof("the proof's key is too short")
            claims = jwt.decode(
                proof,
                key=key.key,
                algorithms=[alg],
                options={"require": ["jti", "htm", "htu", "iat", "ath"], "verify_iat": False},
            )
        except (jwt.PyJWTError, ValueError, TypeError) as exc:
            if isinstance(exc, BadProof):
                raise
            raise BadProof("the proof does not verify") from exc
        self._for_this_call(claims, token, path)
        name = hashlib.sha256(f"{bound_to}.{claims['jti']}".encode()).hexdigest()
        if self.db is None:
            self._once(name)
            return
        try:
            new = await self.db.first_use(name, REMEMBER_S)
        except OSError as exc:
            raise BadProof("the proof cannot be recorded as used") from exc
        if not new:
            raise BadProof("the proof was used before")

    def _for_this_call(self, claims: dict[str, Any], token: str, path: str) -> None:
        jti, iat, htu = claims["jti"], claims["iat"], claims["htu"]
        if not isinstance(jti, str) or not 0 < len(jti) <= 256:
            raise BadProof("the proof has no usable id")
        if claims["ath"] != _b64(hashlib.sha256(token.encode()).digest()):
            raise BadProof("the proof is for another token")
        try:
            here = isinstance(htu, str) and _address(htu) == _address(self.config.url.rstrip("/") + path)
        except ValueError:
            here = False
        if claims["htm"] != "POST" or not here:
            raise BadProof("the proof is for another address")
        if isinstance(iat, bool) or not isinstance(iat, int | float):
            raise BadProof("the proof does not say when it was made")
        now = self.clock()
        if not now - self.config.max_age_s <= iat <= now + LEEWAY_S:
            raise BadProof("the proof was not made now")

    def _once(self, name: str) -> None:
        now = self.clock()
        while self.ends and self.ends[0][0] < now:
            (self.folder / heapq.heappop(self.ends)[1]).unlink(missing_ok=True)
        if len(self.ends) >= MAX_REMEMBERED:  # forgetting one early would let it be used again
            raise BadProof("too many proofs in a short time")
        try:
            os.close(os.open(self.folder / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError as exc:
            raise BadProof("the proof was used before") from exc
        except OSError as exc:
            raise BadProof("the proof cannot be recorded as used") from exc
        heapq.heappush(self.ends, (now + REMEMBER_S, name))
