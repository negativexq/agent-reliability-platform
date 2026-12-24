"""One caller cannot take the API from the others.

A caller is an API key or a console session. Two limits, both per caller:

- **At once** (`api_concurrent_requests`): the API works on so many requests of one caller; the next ones
  wait for their turn and are answered then. This is what keeps the others fast: forty slow reads of one
  key would otherwise hold every thread there is.
- **Per minute** (`api_requests_per_minute`): 429 with Retry-After past that, for a script that loops.
  What agents and gateways send (traces, receipts) is not counted: an exporter may drop what is refused.

The counts are in this process, so with several replicas each has its own. A request without a credential
is not counted: it does no more than being refused, and a flood of those is for the proxy in front.
"""

import asyncio
import hashlib
import math
import time
from collections import deque
from dataclasses import dataclass, field
from http.cookies import CookieError, SimpleCookie

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agentrel_api.core.auth import SESSION_COOKIE, VIA_MCP
from agentrel_api.core.config import get_settings
from agentrel_api.core.errors import error_response

API = "/api/v1/"
# has a limit of its own, and its tools call the API: holding a turn while they wait for one would never end
MCP = "/api/v1/mcp"
SENT_BY_MACHINES = frozenset(
    API + p for p in ("traces/ingest", "traces/otlp", "otlp/v1/traces", "tool-receipts", "model-requests")
)
WAITING, PATIENCE_S = 200, 30.0  # how many of one caller may wait, and for how long


class RateLimit:
    """Requests per caller in a sliding minute, kept in this process."""

    def __init__(self) -> None:
        self.hits: dict[str, deque[float]] = {}

    @staticmethod
    def _id(key: str) -> str:
        return hashlib.sha256(key.encode()).hexdigest()

    def forget(self, key: str) -> None:
        """A key that turned out not to exist: made-up keys must not fill the memory."""
        self.hits.pop(self._id(key), None)

    def wait(self, key: str, per_minute: int) -> int:
        """0 when the request may go ahead (and counts it), else seconds until it may."""
        if per_minute <= 0:
            return 0
        now = time.monotonic()
        q = self.hits.setdefault(self._id(key), deque())
        while q and q[0] <= now - 60:
            q.popleft()
        if len(q) >= per_minute:
            return max(1, math.ceil(q[0] + 60 - now))
        q.append(now)
        if len(self.hits) > 10_000:  # drop keys that went quiet
            for k in [k for k, v in self.hits.items() if not v or v[-1] <= now - 60]:
                del self.hits[k]
        return 0


@dataclass
class _Turns:
    free: asyncio.Semaphore
    here: int = field(default=0)  # working and waiting


def _caller(headers: Headers) -> str | None:
    auth = headers.get("authorization", "")
    if auth:  # as in `get_principal`, a key goes before the cookie
        return auth[7:].strip() or None if auth.lower().startswith("bearer ") else None
    try:
        found = SimpleCookie(headers.get("cookie", "")).get(SESSION_COOKIE)
    except CookieError:
        return None
    return found.value or None if found else None


class FairUse:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.rate = RateLimit()
        self.turns: dict[str, _Turns] = {}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if scope["type"] != "http" or not path.startswith(API) or path.startswith(MCP):
            await self.app(scope, receive, send)
            return
        caller = _caller(Headers(scope=scope))
        if caller is None:
            await self.app(scope, receive, send)
            return

        async def refuse(status: int, code: str, why: str, after: int) -> None:
            answer = error_response(status, code, f"{why}: try again in {after}s", {"retry_after_s": after})
            answer.headers["Retry-After"] = str(after)
            await answer(scope, receive, send)

        s = get_settings()
        sent_by_machine = scope["method"] == "POST" and path.rstrip("/") in SENT_BY_MACHINES
        counted = not (sent_by_machine or scope.get(VIA_MCP))
        if counted and (after := self.rate.wait(caller, s.api_requests_per_minute)):
            await refuse(429, "rate_limited", "too many requests with this key or session", after)
            return

        async def seen(message: Message) -> None:
            if message["type"] == "http.response.start" and message["status"] == 401:
                self.rate.forget(caller)
            await send(message)

        at_once = s.api_concurrent_requests
        if at_once <= 0:
            await self.app(scope, receive, seen)
            return
        turns = self.turns.setdefault(caller, _Turns(asyncio.Semaphore(at_once)))
        if turns.here >= at_once + WAITING:
            await refuse(503, "busy", "too many requests with this key or session at once", 1)
            return
        turns.here += 1
        try:
            try:
                await asyncio.wait_for(turns.free.acquire(), PATIENCE_S)
            except TimeoutError:
                await refuse(503, "busy", "too many requests with this key or session at once", 1)
                return
            try:
                await self.app(scope, receive, seen)
            finally:
                turns.free.release()
        finally:
            turns.here -= 1
            if not turns.here:
                self.turns.pop(caller, None)
