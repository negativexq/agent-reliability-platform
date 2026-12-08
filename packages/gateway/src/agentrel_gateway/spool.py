"""The gateway's local spool: every signed envelope is written here, flushed to disk, before the
agent gets its answer, and sent to the platform from here. A tool call never waits for the
platform, and nothing signed is lost when the platform or the gateway restarts.

Files in the spool directory:
- `spool.jsonl`: one envelope per line, with its kind, seq and digest;
- `acked`: how many bytes of it the platform has acknowledged;
- `head.json`: the chain's head, kept when the spool is compacted.
"""

import base64
import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

COMPACT_AT_BYTES = 8 * 1024 * 1024


class SpoolError(OSError):
    pass


@dataclass(frozen=True)
class Record:
    kind: str  # receipt | checkpoint
    seq: int
    digest: str | None
    envelope: dict[str, Any]


class Spool:
    def __init__(self, directory: str | Path, before_compact: Callable[[set[str]], None] | None = None):
        """`before_compact`: called with the receipt ids the spool holds, before it is emptied."""
        self.before_compact = before_compact
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.file = self.dir / "spool.jsonl"
        self.file.touch(mode=0o600, exist_ok=True)
        if self._acked() > self.file.stat().st_size:
            # a crash during compaction, after the spool was emptied and before its
            # acknowledgement was reset: everything it held was acknowledged
            self._write(self.dir / "acked", "0")

    # ------------------------------------------------------------------ writing

    def append(self, record: Record) -> None:
        """Durable before it returns; raises SpoolError otherwise."""
        line = json.dumps(
            {"kind": record.kind, "seq": record.seq, "digest": record.digest, "envelope": record.envelope},
            separators=(",", ":"),
        )
        try:
            with self.file.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
                f.flush()
                os.fsync(f.fileno())
        except OSError as exc:
            raise SpoolError(f"cannot write the spool: {exc}") from exc

    # ------------------------------------------------------------------ the chain's head

    def head(self) -> tuple[int, str | None]:
        """The last receipt's seq and digest, to resume the chain after a restart."""
        seq, digest = 0, None
        saved = self.dir / "head.json"
        if saved.exists():
            h = json.loads(saved.read_text())
            seq, digest = h["seq"], h["digest"]
        with self.file.open(encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    r = json.loads(line)
                    if r["kind"] == "receipt" and r["seq"] > seq:
                        seq, digest = r["seq"], r["digest"]
        return seq, digest

    def receipt_ids(self) -> set[str]:
        """The receipt ids of the receipts the spool holds (not yet compacted away)."""
        out = set()
        with self.file.open(encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    r = json.loads(line)
                    if r["kind"] == "receipt":
                        payload = json.loads(base64.b64decode(r["envelope"]["payload"]))
                        out.add(str(payload.get("receipt_id")))
        return out

    # ------------------------------------------------------------------ shipping

    def _acked(self) -> int:
        p = self.dir / "acked"
        return int(p.read_text()) if p.exists() else 0

    def pending(self, limit: int) -> tuple[list[Record], int]:
        """Up to `limit` records not yet acknowledged, and the offset after them."""
        out: list[Record] = []
        with self.file.open("rb") as f:
            f.seek(self._acked())
            while len(out) < limit:
                line = f.readline()
                if not line.endswith(b"\n"):  # end of file, or a line still being written
                    break
                r = json.loads(line)
                out.append(Record(r["kind"], r["seq"], r["digest"], r["envelope"]))
            return out, f.tell() if out else self._acked()

    def ack(self, offset: int) -> None:
        self._write(self.dir / "acked", str(offset))
        if offset >= COMPACT_AT_BYTES and offset == self.file.stat().st_size:
            self._compact()

    def backlog(self) -> int:
        """Bytes written but not acknowledged."""
        return self.file.stat().st_size - self._acked()

    def _compact(self) -> None:
        """Empties the spool once all of it is acknowledged. The chain's head is on disk first,
        or a restart would begin the chain again; a crash after emptying it is repaired when
        the spool is opened."""
        seq, digest = self.head()
        if self.before_compact is not None:
            self.before_compact(self.receipt_ids())
        self._write(self.dir / "head.json", json.dumps({"seq": seq, "digest": digest}))
        with self.file.open("r+") as f:
            f.truncate(0)
            os.fsync(f.fileno())
        self._write(self.dir / "acked", "0")

    def _write(self, path: Path, text: str) -> None:
        """Replaces a small file atomically and durably: written, flushed, renamed, and the
        rename itself flushed with the directory."""
        tmp = path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        fd = os.open(self.dir, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
