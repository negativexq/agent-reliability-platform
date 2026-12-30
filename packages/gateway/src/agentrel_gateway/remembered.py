"""What a session must not forget when the gateway stops (ADR-0034).

A gateway that starts again has lost its sessions. For most of what it knew that is safe: a fact it no
longer has, or a customer it no longer knows, makes the policy refuse. Four things work the other way
round, because there nothing known means nothing happened yet: how often a tool was called, which
idempotency keys were used, that private data and outside content were seen, and which user the session is
for. Those are kept, one small file per session under `<spool_dir>/sessions`.

A file holds tool names, times, labels, idempotency keys with a digest of the arguments they were used with,
the open questions of tools as digests, and the user as a keyed hash; no answer. Of a call whose outcome was
open when the agent was answered it also has the arguments, as they are in its receipt (ADR-0070). It is
written before the call goes out and survives the process. It is not flushed to the disk, so a power loss
can lose the last call. A file that cannot be read makes the session one whose past is not known, and the
engine refuses what the policy limits.

Several gateways of one agent can keep them in one folder (ADR-0041). Each then reads the file, decides and
writes it while it holds the session's lock, so two calls at two gateways do not both count as the first.
Gateways on different machines can keep them in PostgreSQL instead (`shared_db`, ADR-0046).

What the policy's `totals` count goes over all sessions (ADR-0059). It lies beside them, one file for each
total, and for each customer if it is counted for each.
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
from collections.abc import AsyncIterator, Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol

from agentrel_guardrails import GuardrailPolicy, SessionState
from agentrel_guardrails.policy import TAINTS

from agentrel_gateway.spool import SpoolError
from agentrel_gateway.totals import KEEP_S, Ledger, read

log = logging.getLogger("agentrel_gateway")
NOT_NOW = "what the session did cannot be read or written right now"
LOCK_WAIT_S = 2.0  # a lock is held for the time it takes to read a small file, decide and write it


class SessionBusy(Exception):
    """Another gateway holds the session and does not let go of it."""


class StateUnavailable(Exception):
    """What the session did cannot be read or written now. The next call may find it again."""


@dataclass
class Past:
    guard: SessionState = field(default_factory=SessionState)
    user: str | None = None  # keyed hash of the first user a token named
    known: bool = True  # False: there is a file, and it cannot be read


class Turn(Protocol):
    """A session while one gateway holds it. Nothing but `save` may be awaited meanwhile."""

    past: Past | None  # what every gateway knows of it; None: only this one has it, and knows it

    async def save(self, p: Past) -> None: ...

    async def totals(self, keys: Mapping[str, str]) -> tuple[float, dict[str, Ledger | None]]:
        """The time, and each total by its key (key -> period), held until the turn ends. None: one that
        cannot be read."""
        ...

    async def keep_totals(self, ledgers: Mapping[str, Ledger]) -> None: ...


class Store(Protocol):
    """Where the sessions are kept: `Remembered` or `SharedDb`."""

    def turn(self, credential: str, sid: str) -> contextlib.AbstractAsyncContextManager[Turn]: ...

    async def others(self, credentials: Iterable[str], sid: str) -> dict[str, Past]:
        """What other agents did under this session id, by credential, for those that did something."""
        ...

    async def place(self) -> str | None: ...

    async def sums(self, keys: Mapping[str, str]) -> dict[str, Decimal | None]:
        """How much of each total is used up, to show it: nothing is held."""
        ...

    async def sweep(self) -> None: ...

    async def there(self) -> bool:
        """Whether a call could be decided now."""
        ...


def limits(policy: GuardrailPolicy) -> dict[str, str]:
    return {n: t.rate_limit.per for n, t in policy.tools.items() if t.rate_limit is not None}


def past(text: str) -> Past:
    """What `body` made. One that cannot be read is a past that is not known."""
    try:
        d = json.loads(text)
        guard = SessionState(
            calls={str(k): [float(x) for x in v] for k, v in d["calls"].items()},
            idempotency={str(k): str(v) for k, v in d["idempotency"].items()},
            taint={str(k): str(v) for k, v in d["taint"].items()},
            counted={
                str(k): {
                    "until": float(c["until"]),
                    "tries": [str(x) for x in c["tries"]],
                    "in": dict(c["in"]),
                }
                for k, c in d.get("counted", {}).items()  # not in one from before ADR-0059
            },
            asked={str(k): str(v) for k, v in d.get("asked", {}).items()},  # nor this before ADR-0069
            later={str(k): _note(v) for k, v in d.get("later", {}).items()},  # nor this before ADR-0070
        )
        return Past(guard, None if d["user"] is None else str(d["user"]))
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return _unknown(exc)


def _note(d: Mapping[str, Any]) -> dict[str, Any]:
    if d["state"] not in ("open", "done", "not_done", "unknown"):
        raise ValueError("a call is noted with a state that is none")
    texts = {k: str(d[k]) for k in ("tool", "state", "says")}
    task = None if d["task"] is None else str(d["task"])
    return {**texts, "args": dict(d["args"]), "at": float(d["at"]), "task": task, "heard": bool(d["heard"])}


def _unknown(exc: Exception) -> Past:
    log.error("a session's past cannot be read, what the policy limits is refused: %s", exc)
    return Past(SessionState(taint=dict.fromkeys(TAINTS, "unknown")), known=False)


def body(p: Past, limited: dict[str, str], now: float) -> dict[str, Any]:
    calls = {
        tool: [t for t in p.guard.calls[tool] if per == "session" or now - t < 60]
        for tool, per in limited.items()
        if tool in p.guard.calls
    }
    g = p.guard
    more = {k: v for k, v in (("counted", g.counted), ("asked", g.asked), ("later", g.later)) if v}
    return {
        "calls": calls,
        "idempotency": p.guard.idempotency,
        "taint": p.guard.taint,
        "user": p.user,
        **more,
    }


def nothing(doc: Mapping[str, Any]) -> bool:
    """Whether there is nothing in it that a gateway would have to remember. That is written down too where
    something was before, or a question that was answered would be open again."""
    return not any(any(v.values()) if k == "calls" else v for k, v in doc.items())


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
        self.totals = self.dir.parent / "totals"
        self.totals.mkdir(exist_ok=True, mode=0o700)
        self.locks = self.dir.parent / "locks" if shared else None
        if self.locks is not None:
            self.locks.mkdir(exist_ok=True, mode=0o700)
            self._name_folder()
        self.idle_s, self.clock = idle_s, clock
        self.limited = limits(policy)
        for p in self.dir.iterdir():
            with self.locked(p.name), contextlib.suppress(FileNotFoundError):
                if (p.suffix == ".tmp" and not shared) or self._idle(p):
                    p.unlink()
        self._sweep_totals()

    def _name_folder(self) -> None:
        """Gives the folder an id, once, whichever gateway comes first. Gateways that name the same one do
        share it, which two that each have *a* shared folder may not."""
        with self.locked("id"):
            if self.folder() is None:
                tmp = self.dir.parent / "id.tmp"
                tmp.write_text(secrets.token_hex(16))
                os.replace(tmp, self.dir.parent / "id")

    def folder(self) -> str | None:
        """The id of the shared folder, read again each time: a disk can go away under a gateway."""
        if self.locks is None:
            return None
        try:
            found = (self.dir.parent / "id").read_text().strip()
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            log.error("the shared folder does not say which it is: %s", exc)
            return None
        return found if re.fullmatch(r"[0-9a-f]{32}", found) else None

    async def place(self) -> str | None:
        return self.folder()

    # ------------------------------------------------------------------ totals

    def secret(self) -> bytes:
        """What customers are hashed with when the configuration has no `user_key`: made once, and not the
        signing key, or a new one of those would start every customer anew."""
        path = self.totals / "secret"
        with contextlib.suppress(FileExistsError):
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(secrets.token_bytes(32))
        if len(found := path.read_bytes()) != 32:
            raise SpoolError(f"{path} is not what the gateway wrote")
        return found

    def ledger(self, key: str, per: str) -> Ledger | None:
        try:
            return read(per, json.loads((self.totals / f"{key}.json").read_text(encoding="utf-8")))
        except FileNotFoundError:
            return Ledger(per)
        except (OSError, ValueError) as exc:
            log.error("a total cannot be read, what counts in it is refused: %s", exc)
            return None

    def keep_ledger(self, key: str, ledger: Ledger) -> None:
        path = self.totals / f"{key}.json"
        try:
            replace(path, ledger.body())
        except OSError as exc:
            raise SpoolError(f"cannot write what was done in total: {exc}") from exc

    async def sums(self, keys: Mapping[str, str]) -> dict[str, Decimal | None]:
        found = {k: self.ledger(k, per) for k, per in keys.items()}  # a file is replaced whole
        return {k: v.used(self.clock()) if v else None for k, v in found.items()}

    def _sweep_totals(self) -> None:
        def old(p: Path) -> bool:
            with contextlib.suppress(OSError):
                return time.time() - p.stat().st_mtime > KEEP_S
            return False

        if found := [p for p in self.totals.glob("*.json") if old(p)]:
            with self.locked("totals"):  # or one that is written to at this moment would be lost
                for p in found:
                    if old(p):
                        p.unlink(missing_ok=True)

    async def sweep(self) -> None:
        self._sweep_totals()

    async def there(self) -> bool:
        return self.locks is None or self.folder() is not None  # of its own disk `stopped` tells

    def held(self, credential: str, sid: str) -> contextlib.AbstractContextManager[None]:
        return self.locked(self._path(credential, sid).name)

    @contextlib.asynccontextmanager
    async def turn(self, credential: str, sid: str) -> AsyncIterator[Turn]:
        """Held while the session is read, decided about and written. Raises SessionBusy."""
        with self.held(credential, sid), contextlib.ExitStack() as held:
            found = None if self.locks is None else self.load(credential, sid)
            yield _FileTurn(self, credential, sid, found, held)

    @contextlib.contextmanager
    def locked(self, name: str) -> Iterator[None]:
        if self.locks is None:
            yield
            return
        # a fixed set of files that stay: one that is removed could be locked by two at once
        try:
            lock = open(self.locks / name[:2], "a")  # noqa: SIM115
        except OSError as exc:
            log.error("the shared folder cannot be used: %s", exc)
            raise StateUnavailable(NOT_NOW) from exc
        with lock as f:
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
        """Raises StateUnavailable. A file that cannot be opened now says nothing about the session; one that
        does not say what a gateway wrote does, and for good."""
        p = self._path(credential, sid)
        try:
            if self._idle(p):
                p.unlink()
                return Past()
            return past(p.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return Past()
        except ValueError as exc:
            return _unknown(exc)
        except OSError as exc:
            log.error("a session's file cannot be read now: %s", exc)
            raise StateUnavailable(NOT_NOW) from exc

    async def others(self, credentials: Iterable[str], sid: str) -> dict[str, Past]:
        # no lock: a file is replaced whole, and what an agent has seen is in it before its call goes out
        found = {}
        for c in credentials:
            p = self._path(c, sid)
            try:
                if not self._idle(p):
                    found[c] = past(p.read_text(encoding="utf-8"))
            except FileNotFoundError:
                continue
            except ValueError as exc:
                found[c] = _unknown(exc)
            except OSError as exc:
                log.error("a session's file cannot be read now: %s", exc)
                raise StateUnavailable(NOT_NOW) from exc
        return found

    def save(self, credential: str, sid: str, p: Past) -> None:
        """Raises SpoolError: a call that nobody would remember must not go out."""
        if not p.known:
            return  # what cannot be read stays as it is, or the next start would trust half of it
        now = self.clock()
        doc, path = body(p, self.limited, now), self._path(credential, sid)
        if nothing(doc) and not path.exists():
            return
        try:
            replace(path, doc)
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
        with contextlib.suppress(OSError, SessionBusy), self.held(credential, sid):
            if self.locks is None or self._idle(p):  # idle here, and maybe not at another gateway
                p.unlink()


class _FileTurn:
    def __init__(
        self,
        files: Remembered,
        credential: str,
        sid: str,
        found: Past | None,
        held: contextlib.ExitStack[bool | None],
    ):
        self.files, self.of, self.past, self.held = files, (credential, sid), found, held

    async def save(self, p: Past) -> None:
        self.files.save(*self.of, p)

    async def totals(self, keys: Mapping[str, str]) -> tuple[float, dict[str, Ledger | None]]:
        self.held.enter_context(self.files.locked("totals"))  # one for all: always taken after a session's
        return self.files.clock(), {k: self.files.ledger(k, per) for k, per in keys.items()}

    async def keep_totals(self, ledgers: Mapping[str, Ledger]) -> None:
        for key, ledger in ledgers.items():
            self.files.keep_ledger(key, ledger)


def replace(path: Path, doc: dict[str, Any]) -> None:
    """Written whole, and put in the place of the old one."""
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(doc, f)
    os.replace(tmp, path)
