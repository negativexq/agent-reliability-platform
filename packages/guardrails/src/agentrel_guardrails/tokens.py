"""Capability tokens: proof that the tool gateway allowed one specific critical call (§21).

A tool gateway is only an enforcement boundary if critical tools cannot be reached around it.
The gateway signs each allowed critical call (over tool, canonical arguments, session,
approval id, expiry and a nonce); the system of record verifies the token and
refuses calls without one. Nonces are single-use, so a token cannot be replayed, and the
argument digest means a token for one refund cannot authorize a different one.

Two kinds, by the key:

- `v2`, an Ed25519 key: the gateway signs and the backend has only the public key, so it can check a
  token and cannot make one. `GatewayTokens` is the backend's side, ready to use.
- `v1`, HMAC with one key that both hold: whoever can check a token can also make one.

A backend takes only the kind its key is for; the token does not get to choose. A key comes from a secret
store / environment, never from source code.
"""

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from collections.abc import Callable, Sequence
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from agentrel_guardrails.approvals import canonical

SHARED, SIGNED = "v1", "v2"
MAX_TTL_S = 300
# the Ed25519 signature is over this and the token, so a key that signs other things too makes no tokens
SIGNED_FOR = b"agentrel capability token\n"

IssuerKey = bytes | Ed25519PrivateKey
CheckerKey = bytes | Ed25519PublicKey


class TokenError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def args_digest(args: dict[str, Any]) -> str:
    return hashlib.sha256(canonical(args).encode()).hexdigest()


def _mac(key: bytes, version: str, body: str) -> bytes:
    if len(key) < 16:
        raise ValueError("capability token key must be at least 16 bytes")
    return hmac.new(key, f"{version}.{body}".encode(), hashlib.sha256).digest()


def issue(
    key: IssuerKey,
    *,
    tool: str,
    args: dict[str, Any],
    session: str,
    approval_id: str | None = None,
    ttl_s: int = 60,
    now: float | None = None,
) -> str:
    payload = {
        "tool": tool,
        "args": args_digest(args),
        "session": session,
        "approval_id": approval_id,
        "exp": int((now or time.time()) + min(ttl_s, MAX_TTL_S)),
        "nonce": secrets.token_hex(12),
    }
    body = _b64(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode())
    if isinstance(key, Ed25519PrivateKey):
        return f"{SIGNED}.{body}.{_b64(key.sign(SIGNED_FOR + f'{SIGNED}.{body}'.encode()))}"
    return f"{SHARED}.{body}.{_b64(_mac(key, SHARED, body))}"


def _made_with(key: CheckerKey, version: str, body: str, sig: str) -> bool:
    if isinstance(key, Ed25519PublicKey):
        if version != SIGNED:
            return False
        try:
            key.verify(_unb64(sig), SIGNED_FOR + f"{version}.{body}".encode())
        except (InvalidSignature, ValueError):
            return False
        return True
    expected = _b64(_mac(key, version, body))
    return version == SHARED and hmac.compare_digest(expected.encode(), sig.encode())


def _opened(
    keys: Sequence[CheckerKey],
    token: str | None,
    tool: str,
    args: dict[str, Any],
    session: str,
    now: float | None,
) -> dict[str, Any]:
    """The payload of a token that is good for this call, whether or not it was used before."""
    if not token:
        raise TokenError("missing", "a gateway capability token is required for this tool")
    try:
        version, body, sig = token.split(".")
    except ValueError as exc:
        raise TokenError("malformed", "malformed capability token") from exc
    if not any(_made_with(key, version, body, sig) for key in keys):
        raise TokenError("bad_signature", "capability token signature is invalid")
    payload: dict[str, Any] = json.loads(_unb64(body))
    if payload.get("exp", 0) < (now or time.time()):
        raise TokenError("expired", "capability token expired")
    if payload.get("tool") != tool or payload.get("session") != session:
        raise TokenError("wrong_scope", "capability token was issued for another tool or session")
    if payload.get("args") != args_digest(args):
        raise TokenError("args_mismatch", "capability token was issued for different arguments")
    return payload


def verify(
    key: CheckerKey | Sequence[CheckerKey],
    token: str | None,
    *,
    tool: str,
    args: dict[str, Any],
    session: str,
    used_nonces: set[str],
    now: float | None = None,
) -> dict[str, Any]:
    """Returns the payload, marking its nonce used. Raises TokenError otherwise."""
    keys = [key] if isinstance(key, bytes | Ed25519PublicKey) else key
    payload = _opened(keys, token, tool, args, session, now)
    if payload["nonce"] in used_nonces:
        raise TokenError("replayed", "capability token was already used")
    used_nonces.add(payload["nonce"])
    return payload


class GatewayTokens:
    """The backend's side: refuses a critical call that did not come through the gateway.

        tokens = GatewayTokens(["<public key from `agentrel-gateway pubkey`>"])
        tokens.check(request.headers.get("X-Gateway-Token"), tool="execute_refund", args=body, session=sid)

    `args` are the arguments exactly as they were sent. Two keys are taken while one replaces the other.
    Used tokens are remembered in this process until they expire. A backend with several processes gives
    `first_use(nonce, expires_at)`, which says once per nonce that it is new, for all of them together: in
    PostgreSQL, whether `INSERT ... ON CONFLICT DO NOTHING` added a row."""

    def __init__(
        self,
        public_keys: Sequence[str],
        first_use: Callable[[str, int], bool] | None = None,
        clock: Callable[[], float] = time.time,
    ):
        from agentrel_guardrails.receipts import load_public_key

        if not public_keys or isinstance(public_keys, str):
            raise ValueError("give a list with the gateway's public key")
        self.keys = [load_public_key(k) for k in public_keys]
        self.first_use = first_use or self._first_here
        self.clock = clock
        self._used: dict[str, int] = {}
        self._lock = threading.Lock()

    def _first_here(self, nonce: str, expires_at: int) -> bool:
        with self._lock:
            now = self.clock()
            # in the order they were used; those before the first that is still good have expired too, or
            # wait for it at most MAX_TTL_S
            while self._used and self._used[next(iter(self._used))] < now:
                del self._used[next(iter(self._used))]
            if nonce in self._used:
                return False
            self._used[nonce] = expires_at
            return True

    def check(self, token: str | None, *, tool: str, args: dict[str, Any], session: str) -> dict[str, Any]:
        """Returns what the token says (its `approval_id` for one). Raises TokenError: refuse the call."""
        payload = _opened(self.keys, token, tool, args, session, self.clock())
        if not self.first_use(payload["nonce"], payload["exp"]):
            raise TokenError("replayed", "capability token was already used")
        return payload
