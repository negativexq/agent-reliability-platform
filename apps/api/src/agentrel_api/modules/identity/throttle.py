"""How often a password may be guessed: failed sign-ins per email and per address.

The counts are in PostgreSQL, so a restart forgets nothing and every API replica sees the same ones. An
attempt is counted **before** its password is looked at, and taken back when it was right: a hundred
guesses sent at once are counted as a hundred, not as the one that was finished first.

- `PER_EMAIL` guesses at one account, wherever they come from.
- `PER_ADDRESS` guesses from one address at any accounts. It is higher, as an office can share an address.

A window starts with the first failure and ends `WINDOW` later. Trying meanwhile does not make it longer.

Behind a proxy every request comes from the proxy. uvicorn puts the client's own address in its place when
`FORWARDED_ALLOW_IPS` names the proxy. If it does not, the address is unknown and only the email counts:
one limit for everybody behind the proxy would let a stranger lock them all out.

Rows hold a hash of the email or address and go within the hour after their window.
"""

import hashlib
import ipaddress
import logging
import math
from datetime import timedelta

from fastapi import Request
from sqlalchemy import case, delete, func, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from agentrel_api.core.errors import AppError
from agentrel_api.modules.identity.models import SignInFailures

PER_EMAIL, PER_ADDRESS, WINDOW = 10, 100, timedelta(minutes=10)
log = logging.getLogger("agentrel.auth")


class TooManyAttempts(AppError):
    status_code = 429
    code = "too_many_attempts"


def address_of(request: Request) -> str | None:
    """The client's address, or None when a proxy hides it. IPv6 by /64: that is what one client gets."""
    host = request.client.host if request.client else ""
    forwarded = [f.strip() for f in ",".join(request.headers.getlist("x-forwarded-for")).split(",")]
    if any(forwarded) and not any(f in (host, f"[{host}]") or f.startswith(f"{host}:") for f in forwarded):
        log.warning(
            "sign-ins come through a proxy that FORWARDED_ALLOW_IPS does not name: no limit per address",
            extra={"proxy": host},
        )
        return None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is None:
            return str(ipaddress.ip_network((ip, 64), strict=False))
        ip = ip.ipv4_mapped
    return str(ip)


def _key(kind: str, value: str) -> str:
    return hashlib.sha256(f"{kind}:{value}".encode()).hexdigest()


def _count(db: Session, key: str, limit: int) -> int | None:
    """Counts one attempt. Returns the seconds to wait when there were too many, else None."""
    over = SignInFailures.started_at <= func.now() - WINDOW
    q = insert(SignInFailures).values(key=key, failures=1, started_at=func.now())
    failures, left = db.execute(
        q.on_conflict_do_update(
            index_elements=[SignInFailures.key],
            set_={
                # one past the limit says "too many"; counting on would only delay taking one back
                "failures": case((over, 1), else_=func.least(SignInFailures.failures + 1, limit + 1)),
                "started_at": case((over, func.now()), else_=SignInFailures.started_at),
            },
        ).returning(
            SignInFailures.failures,
            func.extract("epoch", SignInFailures.started_at + WINDOW - func.now()),
        )
    ).one()
    return math.ceil(left) if failures > limit else None


def attempt(db: Session, email: str, address: str | None) -> None:
    """Counts an attempt and commits it, or refuses it. Addresses first, always: two attempts that wait for
    each other's rows would never end."""
    for kind, value, limit in (("address", address, PER_ADDRESS), ("email", email, PER_EMAIL)):
        if value is None:
            continue
        wait = _count(db, _key(kind, value), limit)
        if wait is not None:
            db.commit()
            whose = "this email" if kind == "email" else "your network address"
            minutes = max(1, math.ceil(wait / 60))
            raise TooManyAttempts(
                f"Too many failed sign-ins for {whose}. "
                f"Try again in {minutes} minute{'s' if minutes > 1 else ''}.",
                {"retry_after_s": wait},
            )
    db.commit()


def succeeded(db: Session, email: str, address: str | None) -> None:
    """The password was right: the email starts over, and the address gets this attempt back."""
    if address is not None:
        db.execute(
            update(SignInFailures)
            .where(SignInFailures.key == _key("address", address), SignInFailures.failures > 0)
            .values(failures=SignInFailures.failures - 1)
        )
    db.execute(delete(SignInFailures).where(SignInFailures.key == _key("email", email)))


def prune(db: Session) -> int:
    res = db.execute(delete(SignInFailures).where(SignInFailures.started_at <= func.now() - WINDOW))
    return res.rowcount or 0  # type: ignore[attr-defined]
