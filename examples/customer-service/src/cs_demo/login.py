"""The demo's login: the authorization server that says who a tool call is for (ADR-0034).

Served by the demo backend (`cs_demo.backend:app`, port 8101):

    POST /login/token       token exchange (RFC 8693): a customer's session for a token to the gateway,
                            or an agent's token for one its sub-agent calls with
    GET  /login/jwks.json   the public key the gateway verifies it with

A real one checks the customer's own token, and gives a sub-agent no right the agent before it did not
have. This one believes the caller, so that versions of the agent that ask for the wrong customer, or for
too many rights, can be shown: for the demo only. The key lives as long as the
process; the gateway reads the new one after a restart.
"""

import json
import secrets
import time
from typing import Annotated

import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import APIRouter, Form
from fastapi.responses import JSONResponse

ISSUER = "https://login.customer-service.example"
ACTOR = "agent://customer-service"
EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"
SCOPE = "orders:read refunds:write"
SCOPES = {*SCOPE.split(), "addresses:write"}
TTL_S = 300

_key = ec.generate_private_key(ec.SECP256R1())
_kid = f"login-{secrets.token_hex(4)}"
router = APIRouter(prefix="/login")


@router.get("/jwks.json")
def jwks() -> dict:
    public = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(_key.public_key()))
    return {"keys": [{**public, "kid": _kid, "use": "sig", "alg": "ES256"}]}


@router.post("/token", response_model=None)
def token(
    grant_type: Annotated[str, Form()],
    subject_token: Annotated[str, Form(min_length=1, max_length=4096)],
    audience: Annotated[str, Form(min_length=1, max_length=128)],
    scope: Annotated[str, Form(max_length=256)] = SCOPE,
    actor_token: Annotated[str, Form(min_length=1, max_length=128)] = ACTOR,
) -> dict | JSONResponse:
    if grant_type != EXCHANGE:
        return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)
    if not set(scope.split()) <= SCOPES:
        return JSONResponse({"error": "invalid_scope"}, status_code=400)
    user, act = subject_token, {"sub": actor_token}
    if subject_token.count(".") == 2:  # an agent's token: its sub-agent acts, and it stays on record
        try:
            had = jwt.decode(subject_token, _key.public_key(), ["ES256"], audience=audience, issuer=ISSUER)
        except jwt.PyJWTError:
            return JSONResponse({"error": "invalid_request"}, status_code=400)
        user, act = had["sub"], {**act, "act": had["act"]}
    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "sub": user,
        "aud": audience,
        "act": act,
        "scope": scope,
        "iat": now,
        "exp": now + TTL_S,
        "jti": secrets.token_hex(8),
    }
    return {
        "access_token": jwt.encode(claims, _key, algorithm="ES256", headers={"kid": _kid}),
        "issued_token_type": "urn:ietf:params:oauth:token-type:jwt",
        "token_type": "N_A",
        "expires_in": TTL_S,
        "scope": scope,
    }
