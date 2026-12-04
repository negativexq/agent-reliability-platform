"""The gateway's local spool: every signed envelope is written here, flushed to disk, before the
agent gets its answer, and sent to the platform from here. A tool call never waits for the
platform, and nothing signed is lost when the platform or the gateway restarts.

Files in the spool directory:
- `spool.jsonl`: one envelope per line, with its kind, seq and digest;
- `acked`: how many bytes of it the platform has acknowledged;
- `head.json`: the chain's head, kept when the spool is compacted.
"""

import json
import os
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
    def __init__(self, directory: str | Path):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.file = self.dir / "spool.jsonl"
        self.file.touch(mode=0o600, exist_ok=True)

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
        tmp = self.dir / "acked.tmp"
        tmp.write_text(str(offset))
        os.replace(tmp, self.dir / "acked")
        if offset >= COMPACT_AT_BYTES and offset == self.file.stat().st_size:
            self._compact()

    def backlog(self) -> int:
        """Bytes written but not acknowledged."""
        return self.file.stat().st_size - self._acked()

    def _compact(self) -> None:
        seq, digest = self.head()
        tmp = self.dir / "head.tmp"
        tmp.write_text(json.dumps({"seq": seq, "digest": digest}))
        os.replace(tmp, self.dir / "head.json")
        self.file.write_text("")
        (self.dir / "acked").write_text("0")
