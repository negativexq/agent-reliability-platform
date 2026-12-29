"""The gateway's intent journal (ADR-0021 §4): a call is written here, flushed to disk, before
it goes to the upstream, and removed once its receipt is in the spool. A gateway killed in
between finds the call here when it starts again and signs a receipt for it whose outcome is
unknown, so a side effect never goes unrecorded.

One file per call in flight, `intents/<receipt id>.json`, holding the receipt as it was before
the upstream answered, when it was sent, and, for a route with `reconcile`, what the lookup
needs (the arguments it looks up by and the headers forwarded upstream).

A call signed as of unknown outcome whose route can be reconciled moves to `unresolved/`
(`Unresolved`) until the system of record says what became of it. So does one whose answer only
said that the work was accepted.
"""

import json
import logging
import os
import time
from pathlib import Path
from typing import Any
from uuid import UUID

from agentrel_gateway.spool import SpoolError

log = logging.getLogger("agentrel_gateway")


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
        """The entries, each `{receipt_id, receipt, sent_at, reconcile}` (an entry written by an
        older gateway has only the first two)."""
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
