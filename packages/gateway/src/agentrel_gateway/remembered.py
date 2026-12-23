"""What a session must not forget when the gateway stops (ADR-0034).

A gateway that starts again has lost its sessions. For most of what it knew that is safe: a fact it no
longer has, or a customer it no longer knows, makes the policy refuse. Four things work the other way
round, because there nothing known means nothing happened yet: how often a tool was called, which
idempotency keys were used, that private data and outside content were seen, and which user the session is
for. Those are kept, one small file per session under `<spool_dir>/sessions`.

A file holds tool names, times, labels, idempotency keys with a digest of the arguments they were used
with, and the user as a keyed hash; no argument and no answer. It is written before the call goes out and
survives the process. It is not flushed to the disk, so a power loss
can lose the last call. A file that cannot be read makes the session one whose past is not known, and the
engine refuses what the policy limits.
"""

import contextlib
import hashlib
import json
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from agentrel_guardrails import GuardrailPolicy, SessionState
from agentrel_guardrails.policy import TAINTS

from agentrel_gateway.spool import SpoolError

log = logging.getLogger("agentrel_gateway")


@dataclass
class Past:
    guard: SessionState = field(default_factory=SessionState)
    user: str | None = None  # keyed hash of the first user a token named
    known: bool = True  # False: there is a file, and it cannot be read


class Remembered:
    def __init__(
        self,
        spool_dir: str | Path,
        policy: GuardrailPolicy,
        idle_s: float,
        clock: Callable[[], float] = time.time,
    ):
        self.dir = Path(spool_dir) / "sessions"
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.idle_s, self.clock = idle_s, clock
        self.limited = {n: t.rate_limit.per for n, t in policy.tools.items() if t.rate_limit is not None}
        for p in self.dir.iterdir():
            if p.suffix == ".tmp" or self._idle(p):
                p.unlink(missing_ok=True)

    def _path(self, credential: str, sid: str) -> Path:
        # the id comes from the agent, so it is no file name
        return self.dir / (hashlib.sha256(f"{credential}\0{sid}".encode()).hexdigest() + ".json")

    def _idle(self, p: Path) -> bool:
        return self.clock() - p.stat().st_mtime > self.idle_s

    def load(self, credential: str, sid: str) -> Past:
        p = self._path(credential, sid)
        try:
            if self._idle(p):
                p.unlink()
                return Past()
            d = json.loads(p.read_text(encoding="utf-8"))
            guard = SessionState(
                calls={str(k): [float(x) for x in v] for k, v in d["calls"].items()},
                idempotency={str(k): str(v) for k, v in d["idempotency"].items()},
                taint={str(k): str(v) for k, v in d["taint"].items()},
            )
            return Past(guard, None if d["user"] is None else str(d["user"]))
        except FileNotFoundError:
            return Past()
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            log.error("a session's past cannot be read, what the policy limits is refused: %s", exc)
            return Past(SessionState(taint=dict.fromkeys(TAINTS, "unknown")), known=False)

    def save(self, credential: str, sid: str, past: Past) -> None:
        """Raises SpoolError: a call that nobody would remember must not go out."""
        if not past.known:
            return  # what cannot be read stays as it is, or the next start would trust half of it
        now = self.clock()
        calls = {
            tool: [t for t in past.guard.calls[tool] if per == "session" or now - t < 60]
            for tool, per in self.limited.items()
            if tool in past.guard.calls
        }
        body = {"calls": calls, "idempotency": past.guard.idempotency, "taint": past.guard.taint}
        if not (any(calls.values()) or past.guard.idempotency or past.guard.taint or past.user):
            return
        path = self._path(credential, sid)
        tmp = path.with_suffix(".tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({**body, "user": past.user}, f)
            os.replace(tmp, path)
            os.utime(path, (now, now))
        except OSError as exc:
            raise SpoolError(f"cannot write what a session did: {exc}") from exc

    def used(self, credential: str, sid: str) -> None:
        """A refused call keeps the session alive too, as it does in memory."""
        now = self.clock()
        with contextlib.suppress(OSError):
            os.utime(self._path(credential, sid), (now, now))

    def forget(self, credential: str, sid: str) -> None:
        with contextlib.suppress(OSError):
            self._path(credential, sid).unlink()
