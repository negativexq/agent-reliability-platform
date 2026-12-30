"""Which changes are under way, and which were done (ADR-0064, ADR-0068).

A change is known by its place, which is what its record is looked up by, and by what it wants there. While
one is open, "done" is not said for certain of another one that wants something else in the same place. It is
written down before the call leaves, and it counts until what became of it is known, or until it can no longer
arrive.

One gateway keeps this in memory (`Alone`). Copies that share their sessions keep it where those are: in the
folder (`InFolder`) or in PostgreSQL (`shared_db.InDb`). There it names nobody: the place and the value are
hashed with a key that only the copies have. A change that is done stays there for as long as a copy may still
look a second time at an earlier one, so that a newer change is no alarm.
"""

import contextlib
import hmac
import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from agentrel_gateway.remembered import Remembered, SessionBusy, StateUnavailable, replace

log = logging.getLogger("agentrel_gateway")
UNREADABLE_S = 3600.0


@dataclass(frozen=True)
class Change:
    """What one call wants a place of the system of record to be."""

    call: str  # its receipt id
    place: str  # the lookup, what it is looked up by, and the field
    wants: str
    sent_at: float


class Changes(Protocol):
    """All of them raise StateUnavailable when the others cannot be asked or told."""

    async def open(self, c: Change, until: float) -> None:
        """It leaves now, or it left and nobody knows what became of it. It can arrive until then."""
        ...

    async def contested(self, c: Change) -> bool:
        """Whether another call is open that wants something else in the same place."""
        ...

    async def close(self, c: Change) -> None:
        """It was not done, or nobody has to know that it was."""
        ...

    async def done(self, c: Change, until: float) -> None:
        """It was done, and an earlier one may be looked at again until then."""
        ...

    async def later(self, c: Change) -> Literal["open", "done"] | None:
        """What is known of the other calls for this place that were sent after it."""
        ...

    async def sweep(self) -> None: ...


class Alone:
    """In memory. What was done is no news here: the list of second looks is this gateway's own."""

    def __init__(self) -> None:
        self.held: dict[str, tuple[Change, float]] = {}

    def _open(self, c: Change) -> list[Change]:
        now = time.time()
        self.held = {k: v for k, v in self.held.items() if v[1] > now}
        return [o for o, _ in self.held.values() if o.call != c.call and o.place == c.place]

    async def open(self, c: Change, until: float) -> None:
        self.held[c.call] = (c, until)

    async def contested(self, c: Change) -> bool:
        return any(o.wants != c.wants for o in self._open(c))

    async def close(self, c: Change) -> None:
        self.held.pop(c.call, None)

    async def done(self, c: Change, until: float) -> None:
        await self.close(c)

    async def later(self, c: Change) -> Literal["open", "done"] | None:
        return "open" if any(o.sent_at > c.sent_at for o in self._open(c)) else None

    async def sweep(self) -> None:
        pass


def hidden(key: bytes, text: str) -> str:
    return hmac.new(key, text.encode(), "sha256").hexdigest()


class InFolder:
    """One small file for each place, in the folder that the copies share. The clocks of their machines have
    to agree, as for everything in that folder."""

    def __init__(self, folder: Remembered, key: bytes):
        self.folder, self.key = folder, key
        self.dir: Path = folder.dir.parent / "changes"
        self.dir.mkdir(exist_ok=True, mode=0o700)

    def _path(self, c: Change) -> Path:
        return self.dir / f"{hidden(self.key, c.place)}.json"

    def _read(self, path: Path) -> dict[str, Any]:
        """The calls that still count, by receipt id."""
        try:
            found = json.loads(path.read_text(encoding="utf-8"))
            now = time.time()
            return {k: v for k, v in found.items() if v["ends"] > now}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise StateUnavailable("which changes are open cannot be read") from exc

    def _change(self, path: Path, call: str, entry: dict[str, Any] | None) -> None:
        try:
            # never one of the names that a session is locked by
            with self.folder.locked(f"+{path.name[0]}"):
                held = self._read(path)
                held.pop(call, None)
                if entry is not None:
                    held[call] = entry
                    if entry["done"]:  # one of them says that there was a later one
                        old = [k for k, v in held.items() if v["done"] and v["sent"] < entry["sent"]]
                        held = {k: v for k, v in held.items() if k not in old}
                if held:
                    replace(path, held)
                else:
                    path.unlink(missing_ok=True)
        except (OSError, SessionBusy) as exc:
            raise StateUnavailable("which changes are open cannot be written") from exc

    def _entry(self, c: Change, ends: float, done: bool) -> dict[str, Any]:
        return {"wants": hidden(self.key, c.wants), "sent": c.sent_at, "ends": ends, "done": done}

    async def open(self, c: Change, until: float) -> None:
        self._change(self._path(c), c.call, self._entry(c, until, False))

    async def contested(self, c: Change) -> bool:
        wants, held = hidden(self.key, c.wants), self._read(self._path(c))  # a file is replaced whole
        return any(k != c.call and not v["done"] and v["wants"] != wants for k, v in held.items())

    async def close(self, c: Change) -> None:
        self._change(self._path(c), c.call, None)

    async def done(self, c: Change, until: float) -> None:
        self._change(self._path(c), c.call, self._entry(c, until, True))

    async def later(self, c: Change) -> Literal["open", "done"] | None:
        held = self._read(self._path(c)).items()
        newer = [v["done"] for k, v in held if k != c.call and v["sent"] > c.sent_at]
        return ("done" if any(newer) else "open") if newer else None

    async def sweep(self) -> None:
        """Files in which nothing counts any more. One that cannot be read keeps every change of its place
        from leaving, so it goes as well, once what was open in it can no longer arrive."""
        for path in self.dir.glob("*.json"):
            try:
                if not self._read(path):
                    self._change(path, "", None)
            except StateUnavailable:
                with contextlib.suppress(OSError):
                    if time.time() - path.stat().st_mtime > UNREADABLE_S:
                        log.error("removed a file of open changes that could not be read: %s", path.name)
                        path.unlink()
