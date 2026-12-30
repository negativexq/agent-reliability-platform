"""The gateway's intent journal (ADR-0021 §4): a call is written here, flushed to disk, before
it goes to the upstream, and removed once its receipt is in the spool. A gateway killed in
between finds the call here when it starts again and signs a receipt for it whose outcome is
unknown, so a side effect never goes unrecorded.

One file per call in flight, `intents/<receipt id>.json`, holding the receipt as it was before
the upstream answered, when it was sent, and, for a route with `reconcile`, what the lookup
needs (the arguments it looks up by and the headers forwarded upstream).

A call signed as of unknown outcome whose route can be reconciled moves to `unresolved/`
(`Unresolved`) until the system of record says what became of it. So does one whose answer only
said that the work was accepted or started. One that is done is kept in `again/` (`SecondLooks`) if its
tool asks for a second look.
"""

import json
import logging
import os
import time
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from agentrel_gateway.spool import SpoolError

log = logging.getLogger("agentrel_gateway")
ROOM = 1024 * 1024


class Intents:
    def __init__(self, spool_dir: str | Path):
        self.dir = Path(spool_dir) / "intents"
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)

    def open(
        self,
        receipt_id: UUID,
        receipt: dict[str, Any],
        reconcile: dict[str, Any] | None = None,
        counted: dict[str, Any] | None = None,
    ) -> None:
        """Durable before it returns; raises SpoolError otherwise (the call must not go out)."""
        entry = {
            "receipt_id": str(receipt_id),
            "receipt": receipt,
            "sent_at": time.time(),
            "reconcile": reconcile,
            "counted": counted,  # what it added to the totals, to be taken back if it did nothing
        }
        try:
            write_durably(self.dir, f"{receipt_id}.json", entry)
        except OSError as exc:
            raise SpoolError(f"cannot write the intent journal: {exc}") from exc

    def started(self, receipt_id: UUID, task: dict[str, Any]) -> None:
        """The tool gave a number for work that goes on: after a stop it is asked for with that. Durable
        before it returns; raises OSError and ValueError."""
        path = self.dir / f"{receipt_id}.json"
        write_durably(self.dir, path.name, {**json.loads(path.read_text(encoding="utf-8")), "task": task})

    def done(self, receipt_id: UUID) -> None:
        """The call's receipt is in the spool, flushed. The removal is not flushed here: an
        entry a power loss brings back has its receipt id in the spool, so a restart only
        removes it, and `forget` flushes every removal before the spool is compacted."""
        try:
            (self.dir / f"{receipt_id}.json").unlink(missing_ok=True)
        except OSError as exc:  # the receipt is safe; a leftover entry is caught as above
            log.warning("cannot remove an intent: %s", exc)

    def forget(self, receipt_ids: set[str]) -> None:
        """Before the spool is compacted: removes entries whose receipt is in it and flushes the
        directory, with every earlier removal, so none comes back to be signed again as of
        unknown outcome once those receipts leave the spool."""
        for p in self.dir.glob("*.json"):
            if p.stem in receipt_ids:
                p.unlink(missing_ok=True)
        self._sync()

    def _sync(self) -> None:
        _sync_dir(self.dir)

    def pending(self) -> list[dict[str, Any]]:
        """The entries, each `{receipt_id, receipt, sent_at, reconcile}`, and `task` for work that the tool
        said it has started (an entry written by an older gateway has only the first two)."""
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(self.dir.glob("*.json"))]


class Unresolved:
    """Calls signed as of unknown outcome that the gateway still has to look up in the system of
    record, one file each, `unresolved/<receipt id>.json`: the call's tool, context, when it was
    sent, the lookup's arguments and headers, and whether the tool said that it accepted it. Written
    before the unknown receipt is signed, removed once the reconcile receipt is in the spool."""

    def __init__(self, spool_dir: str | Path):
        self.dir = Path(spool_dir) / "unresolved"
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)

    def add(self, receipt_id: str, entry: dict[str, Any]) -> None:
        """Durable before it returns; raises SpoolError otherwise."""
        try:
            write_durably(self.dir, f"{receipt_id}.json", {"receipt_id": receipt_id, **entry})
        except OSError as exc:
            raise SpoolError(f"cannot write the list of unresolved calls: {exc}") from exc

    def get(self, receipt_id: str) -> dict[str, Any] | None:
        try:
            text = (self.dir / f"{receipt_id}.json").read_text(encoding="utf-8")
            return {"receipt_id": receipt_id, **json.loads(text)}
        except FileNotFoundError:
            return None
        except (OSError, ValueError, TypeError) as exc:
            log.error("cannot read the unresolved call %s: %s", receipt_id, exc)
            return None

    def has(self, receipt_id: str) -> bool:
        return (self.dir / f"{receipt_id}.json").exists()

    def remove(self, receipt_id: str) -> None:
        """Flushed: an entry brought back by a power loss would be reconciled a second time."""
        (self.dir / f"{receipt_id}.json").unlink(missing_ok=True)
        _sync_dir(self.dir)

    def all(self) -> list[dict[str, Any]]:
        """One that cannot be read is named in the log, and does not hold up the others."""
        out = []
        for p in sorted(self.dir.glob("*.json")):
            try:
                out.append({"receipt_id": p.stem, **json.loads(p.read_text(encoding="utf-8"))})
            except (OSError, ValueError, TypeError) as exc:
                log.error("cannot read the unresolved call %s: %s", p.name, exc)
        return out

    def count(self) -> int:
        return sum(1 for _ in self.dir.glob("*.json"))


class SecondLooks:
    """Calls that were shown to be done and are looked up once more later (ADR-0064), one file each,
    `again/<receipt id>.json`. They wait for hours, so they are read once, at the start, and kept in memory.
    `place` is what a call changed: once a later call has changed it, the earlier one is not held any more."""

    def __init__(self, spool_dir: str | Path):
        self.dir = Path(spool_dir) / "again"
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.held: dict[str, dict[str, Any]] = {}
        self.at: dict[str, str] = {}  # place: the call held for it
        for p in sorted(self.dir.glob("*.json")):
            try:
                entry = json.loads(p.read_text(encoding="utf-8"))
                times = {k: float(entry[k]) for k in ("due", "sent_at")}
                self._hold({**entry, "place": str(entry["place"]), "receipt_id": p.stem, **times})
            except (OSError, ValueError, TypeError, KeyError) as exc:
                log.error("cannot read the second look at call %s: %s", p.name, exc)

    def add(self, entry: dict[str, Any]) -> None:
        """Durable before it returns; raises SpoolError otherwise."""
        try:
            write_durably(self.dir, f"{entry['receipt_id']}.json", entry)
        except OSError as exc:
            raise SpoolError(f"cannot write the list of second looks: {exc}") from exc
        self._hold(entry)

    def _hold(self, entry: dict[str, Any]) -> None:
        self.settled(entry["place"], entry["sent_at"])
        if entry["place"] in self.at:  # a later call is done there already
            self.remove(entry["receipt_id"])
            return
        self.held[entry["receipt_id"]] = entry
        self.at[entry["place"]] = entry["receipt_id"]

    def settled(self, place: str, sent_at: float) -> None:
        """A call sent then has changed the place: what was asked for before it need not be there any more."""
        before = self.at.get(place)
        if before is not None and self.held[before]["sent_at"] <= sent_at:
            self.remove(before)

    def remove(self, receipt_id: str) -> None:
        """Not flushed: an entry a power loss brings back is looked at a second time, which says the same."""
        if (entry := self.held.pop(receipt_id, None)) is not None:
            self.at.pop(entry["place"], None)
        (self.dir / f"{receipt_id}.json").unlink(missing_ok=True)

    def due(self, now: float) -> list[dict[str, Any]]:
        return [e for e in self.held.values() if e["due"] <= now]


def can_write(directory: Path) -> None:
    """Raises OSError unless a file of some size can be written here now. After a full disk: with room for a
    single line the gateway would take one call and stop again."""
    tmp = directory / f"{uuid4()}.tmp"
    try:
        with tmp.open("wb") as f:
            f.write(bytes(ROOM))
            f.flush()
            os.fsync(f.fileno())
    finally:
        tmp.unlink(missing_ok=True)


def write_durably(directory: Path, name: str, data: dict[str, Any]) -> None:
    """Written to a temporary file, flushed, renamed, and the rename flushed with the directory,
    so a crash leaves the old file or the new one, never half of one."""
    path = directory / name
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        f.write(json.dumps(data))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    _sync_dir(directory)


def _sync_dir(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
