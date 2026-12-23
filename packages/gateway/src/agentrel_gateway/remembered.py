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

Several gateways of one agent can keep them in one folder (ADR-0041). Each then reads the file, decides and
writes it while it holds the session's lock, so two calls at two gateways do not both count as the first.
"""

import contextlib
import fcntl
import hashlib
import json
import logging
import os
import re
import secrets
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from agentrel_guardrails import GuardrailPolicy, SessionState
from agentrel_guardrails.policy import TAINTS

from agentrel_gateway.spool import SpoolError

log = logging.getLogger("agentrel_gateway")
LOCK_WAIT_S = 2.0  # a lock is held for the time it takes to read a small file, decide and write it


class SessionBusy(Exception):
    """Another gateway holds the session and does not let go of it."""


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
        shared: bool = False,
    ):
        """`shared`: other gateways use the folder too."""
        self.dir = Path(spool_dir) / "sessions"
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.locks = self.dir.parent / "locks" if shared else None
        if self.locks is not None:
            self.locks.mkdir(exist_ok=True, mode=0o700)
            self._name_folder()
        self.idle_s, self.clock = idle_s, clock
        self.limited = {n: t.rate_limit.per for n, t in policy.tools.items() if t.rate_limit is not None}
        for p in self.dir.iterdir():
            with self._lock(p.name), contextlib.suppress(FileNotFoundError):
                if (p.suffix == ".tmp" and not shared) or self._idle(p):
                    p.unlink()

    def _name_folder(self) -> None:
        """Gives the folder an id, once, whichever gateway comes first. Gateways that name the same one do
        share it, which two that each have *a* shared folder may not."""
        tmp = self.dir.parent / f"id.{os.getpid()}.{secrets.token_hex(4)}.tmp"
        try:
            tmp.write_text(secrets.token_hex(16))
            with contextlib.suppress(FileExistsError):
                os.link(tmp, self.dir.parent / "id")  # whole or not at all, and only the first
        finally:
            tmp.unlink(missing_ok=True)

    def folder(self) -> str | None:
        """The id of the shared folder, read again each time: a disk can go away under a gateway."""
        if self.locks is None:
            return None
        try:
            found = (self.dir.parent / "id").read_text().strip()
        except (OSError, ValueError) as exc:
            log.error("the shared folder does not say which it is: %s", exc)
            return None
        return found if re.fullmatch(r"[0-9a-f]{32}", found) else None

    def turn(self, credential: str, sid: str) -> contextlib.AbstractContextManager[None]:
        """Held while the session is read, decided about and written. Nothing may be awaited in it.
        Raises SessionBusy."""
        return self._lock(self._path(credential, sid).name)

    @contextlib.contextmanager
    def _lock(self, name: str) -> Iterator[None]:
        if self.locks is None:
            yield
            return
        # a fixed set of files that stay: one that is removed could be locked by two at once
        with open(self.locks / name[:2], "a") as f:
            ends = time.monotonic() + LOCK_WAIT_S
            while True:
                try:
                    fcntl.lockf(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except (BlockingIOError, PermissionError) as exc:
                    if time.monotonic() > ends:
                        raise SessionBusy("another gateway holds this session") from exc
                    time.sleep(0.001)
            yield  # closing the file lets go of it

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
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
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
        p = self._path(credential, sid)
        with contextlib.suppress(OSError, SessionBusy), self.turn(credential, sid):
            if self.locks is None or self._idle(p):  # idle here, and maybe not at another gateway
                p.unlink()
