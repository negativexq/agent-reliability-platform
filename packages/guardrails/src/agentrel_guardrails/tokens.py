"""Capability tokens: proof that the tool gateway allowed one specific critical call (§21).

A tool gateway is only an enforcement boundary if critical tools cannot be reached around it.
The gateway signs each allowed critical call (HMAC-SHA256 over tool, canonical arguments,
session, approval id, expiry and a nonce); the system of record verifies the token and
refuses calls without one. Nonces are single-use, so a token cannot be replayed, and the
argument digest means a token for one refund cannot authorize a different one.

The shared key must come from a secret store / environment, never from source code.
"""

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any

from agentrel_guardrails.approvals import canonical

VERSION = "v1"
MAX_TTL_S = 300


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


def issue(
    key: bytes,
    *,
    tool: str,
    args: dict[str, Any],
    session: str,
    approval_id: str | None = None,
    ttl_s: int = 60,
    now: float | None = None,
) -> str:
    if len(key) < 16:
        raise ValueError("capability token key must be at least 16 bytes")
    payload = {
        "tool": tool,
        "args": args_digest(args),
        "session": session,
        "approval_id": approval_id,
        "exp": int((now or time.time()) + min(ttl_s, MAX_TTL_S)),
        "nonce": secrets.token_hex(12),
    }
    body = _b64(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode())
    sig = _b64(hmac.new(key, f"{VERSION}.{body}".encode(), hashlib.sha256).digest())
    return f"{VERSION}.{body}.{sig}"


def verify(
    key: bytes,
    token: str | None,
    *,
    tool: str,
    args: dict[str, Any],
    session: str,
    used_nonces: set[str],
    now: float | None = None,
) -> dict[str, Any]:
    """Returns the payload, marking its nonce used. Raises TokenError otherwise."""
    if not token:
        raise TokenError("missing", "a gateway capability token is required for this tool")
    try:
        version, body, sig = token.split(".")
    except ValueError as exc:
        raise TokenError("malformed", "malformed capability token") from exc
    expected = _b64(hmac.new(key, f"{version}.{body}".encode(), hashlib.sha256).digest())
    if version != VERSION or not hmac.compare_digest(expected, sig):
        raise TokenError("bad_signature", "capability token signature is invalid")
    payload = json.loads(_unb64(body))
    if payload.get("exp", 0) < (now or time.time()):
        raise TokenError("expired", "capability token expired")
    if payload.get("tool") != tool or payload.get("session") != session:
        raise TokenError("wrong_scope", "capability token was issued for another tool or session")
    if payload.get("args") != args_digest(args):
        raise TokenError("args_mismatch", "capability token was issued for different arguments")
    if payload["nonce"] in used_nonces:
        raise TokenError("replayed", "capability token was already used")
    used_nonces.add(payload["nonce"])
    return payload
