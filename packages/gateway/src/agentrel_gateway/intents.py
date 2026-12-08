"""The gateway's intent journal (ADR-0021 §4): a call is written here, flushed to disk, before
it goes to the upstream, and removed once its receipt is in the spool. A gateway killed in
between finds the call here when it starts again and signs a receipt for it whose outcome is
unknown, so a side effect never goes unrecorded.

One file per call in flight, `intents/<receipt id>.json`, holding the receipt as it was before
the upstream answered.
"""

import json
import logging
import os
from pathlib import Path
from typing import Any
from uuid import UUID

from agentrel_gateway.spool import SpoolError

log = logging.getLogger("agentrel_gateway")


class Intents:
    def __init__(self, spool_dir: str | Path):
        self.dir = Path(spool_dir) / "intents"
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)

    def open(self, receipt_id: UUID, receipt: dict[str, Any]) -> None:
        """Durable before it returns; raises SpoolError otherwise (the call must not go out)."""
        path = self.dir / f"{receipt_id}.json"
        tmp = path.with_suffix(".tmp")
        try:
            with tmp.open("w", encoding="utf-8") as f:
                f.write(json.dumps({"receipt_id": str(receipt_id), "receipt": receipt}))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
            self._sync()
        except OSError as exc:
            raise SpoolError(f"cannot write the intent journal: {exc}") from exc

    def done(self, receipt_id: UUID) -> None:
        """The call's receipt is in the spool. The removal is flushed with the directory, so a
        power loss cannot bring the entry back after the spool was compacted. A file left by a
        crash right here is recognised on restart (its receipt id is in the spool) or removed
        by the next compaction (`forget`)."""
        (self.dir / f"{receipt_id}.json").unlink(missing_ok=True)
        try:
            self._sync()
        except OSError as exc:  # the receipt is safe; a leftover entry is caught as above
            log.warning("cannot flush the intent journal: %s", exc)

    def forget(self, receipt_ids: set[str]) -> None:
        """Before the spool is compacted: removes, durably, entries whose receipt is in it, so
        none is signed again as of unknown outcome once those receipts leave the spool."""
        gone = [p for p in self.dir.glob("*.json") if p.stem in receipt_ids]
        for p in gone:
            p.unlink(missing_ok=True)
        if gone:
            self._sync()

    def _sync(self) -> None:
        fd = os.open(self.dir, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def pending(self) -> list[tuple[UUID, dict[str, Any]]]:
        out = []
        for path in sorted(self.dir.glob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            out.append((UUID(data["receipt_id"]), data["receipt"]))
        return out
