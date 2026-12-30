"""The gateway's local spool: every signed envelope is written here, flushed to disk, before the
agent gets its answer, and sent to the platform from here. A tool call never waits for the
platform, and nothing signed is lost when the platform or the gateway restarts.

Writes are in chain order (the gateway writes under its lock); flushes are grouped: one fsync,
in a thread, covers every envelope written before it started, so concurrent calls share it and
the event loop never waits on the disk (`write`, then `await flushed`). Only flushed envelopes
are shipped: one the platform has must never be lost here, or the restarted chain would fork.

Files in the spool directory:
- `spool.jsonl`: one envelope per line, with its kind, seq and digest;
- `acked`: how many bytes of it the platform has acknowledged;
- `head.json`: the chain's head, kept when the spool is compacted;
- `torn-<time>.jsonl`: a last line cut short by a stop mid-write, set aside when the spool is
  opened (never flushed whole, so never shipped nor answered; the call's intent signs it again).
"""

import asyncio
import base64
import fcntl
import json
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

COMPACT_AT_BYTES = 8 * 1024 * 1024
log = logging.getLogger("agentrel_gateway")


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
        # two processes writing one chain would fork it; the lock goes with the process
        self._held = open(self.dir / "in-use", "a")  # noqa: SIM115
        try:
            fcntl.lockf(self._held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError) as exc:
            raise SpoolError(
                f"{self.dir} is in use by another gateway: each needs its own spool_dir"
            ) from exc
        self.file = self.dir / "spool.jsonl"
        self.file.touch(mode=0o600, exist_ok=True)
        self._set_aside_torn_tail()
        # open for as long as the process: a flush never fails because no more files can be opened, and a
        # receipt that is written is never left there without anybody knowing whether it is on the disk
        self._open = self.file.open("ab")
        if self._acked() > self.file.stat().st_size:
            # a crash during compaction, after the spool was emptied and before its
            # acknowledgement was reset: everything it held was acknowledged
            self._write(self.dir / "acked", "0")
        self._fsync()  # what an earlier process wrote is on disk before any of it is shipped
        self.size = self.file.stat().st_size  # bytes written
        self.durable = self.size  # bytes flushed
        self._flush: asyncio.Future[None] | None = None
        self.failed: SpoolError | None = None  # nobody knows what is on the disk: only a start can tell
        self.stale_ack = False

    def _set_aside_torn_tail(self) -> None:
        """A stop in the middle of a write (killed, power lost, disk full) can leave the last
        line cut short. It was never flushed whole, so no caller got an answer for it and it was
        never shipped (only whole lines are); the call's intent is still in the journal, so the
        call is signed again on recovery. The fragment is kept beside the spool for a person to
        look at, and cut off, so the chain resumes from the last whole receipt. A bad line
        anywhere else is not repaired: the gateway does not start."""
        data = self.file.read_bytes()
        if not data or data.endswith(b"\n"):
            return
        cut = data.rfind(b"\n") + 1
        aside = self.dir / f"torn-{time.time_ns()}.jsonl"
        fd = os.open(aside, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, data[cut:])
            os.fsync(fd)
        finally:
            os.close(fd)
        with self.file.open("r+b") as f:
            f.truncate(cut)
            os.fsync(f.fileno())
        log.warning(
            "spool: set aside %d bytes of a line cut short by a stop, in %s", len(data) - cut, aside.name
        )

    # ------------------------------------------------------------------ writing

    def write(self, record: Record) -> int:
        """Writes the record, not yet flushed; returns the offset `flushed` must reach for it.
        Raises SpoolError."""
        if self.failed:
            raise self.failed
        self._reset_acked()
        line = (
            json.dumps(
                {
                    "kind": record.kind,
                    "seq": record.seq,
                    "digest": record.digest,
                    "envelope": record.envelope,
                },
                separators=(",", ":"),
            ).encode()
            + b"\n"
        )
        try:
            fd = os.open(self.file, os.O_WRONLY | os.O_APPEND)
            try:
                view = memoryview(line)
                while view:
                    view = view[os.write(fd, view) :]
            except OSError:
                self._cut_back(fd)
                raise
            finally:
                os.close(fd)
        except OSError as exc:
            raise SpoolError(f"cannot write the spool: {exc}") from exc
        self.size += len(line)
        return self.size

    def _cut_back(self, fd: int) -> None:
        """A disk that is full takes a part of a line. The next line would be written behind it."""
        try:
            os.ftruncate(fd, self.size)
        except OSError as exc:  # a start sets it aside (`_set_aside_torn_tail`)
            self.failed = SpoolError(f"cannot take back half a line: {exc}")

    async def flushed(self, offset: int) -> None:
        """Returns once everything up to `offset` is on disk; raises SpoolError if it cannot be.
        A failed flush fails every later one too (`failed`): after fsync reports an error, what it did not
        write may be dropped while a retry reports success."""
        while self.durable < offset:
            if self.failed:
                raise self.failed
            if self._flush is None:
                self._flush = asyncio.ensure_future(self._run_flush())
            # shielded: a caller that is cancelled must not cancel the flush the others wait on
            await asyncio.shield(self._flush)

    async def _run_flush(self) -> None:
        target = self.size
        try:
            await asyncio.to_thread(self._fsync)
        except OSError as exc:
            self.failed = SpoolError(f"cannot flush the spool: {exc}")
            raise self.failed from exc
        finally:
            self._flush = None
        self.durable = max(self.durable, target)

    def append(self, record: Record) -> None:
        """Written and flushed before it returns, without the event loop (start-up recovery);
        raises SpoolError otherwise."""
        offset = self.write(record)
        try:
            self._fsync()
        except OSError as exc:
            self.failed = SpoolError(f"cannot flush the spool: {exc}")
            raise self.failed from exc
        self.durable = max(self.durable, offset)

    def _fsync(self) -> None:
        os.fsync(self._open.fileno())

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
        """Up to `limit` flushed records not yet acknowledged, and the offset after them."""
        out: list[Record] = []
        with self.file.open("rb") as f:
            f.seek(self._acked())
            while len(out) < limit and f.tell() < self.durable:
                line = f.readline()
                if not line.endswith(b"\n"):  # end of file, or a line still being written
                    break
                r = json.loads(line)
                out.append(Record(r["kind"], r["seq"], r["digest"], r["envelope"]))
            return out, f.tell() if out else self._acked()

    def ack(self, offset: int) -> None:
        self._write(self.dir / "acked", str(offset))
        # all of it acknowledged, so all of it flushed and no flush running (pending stops at
        # `durable`, and a running flush means `durable` is behind `size`)
        if offset >= COMPACT_AT_BYTES and offset == self.size == self.file.stat().st_size:
            self._compact()

    def backlog(self) -> int:
        """Bytes written but not acknowledged."""
        return 0 if self.stale_ack else self.file.stat().st_size - self._acked()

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
        self.size = self.durable = 0
        self.stale_ack = True
        self._reset_acked()

    def _reset_acked(self) -> None:
        """The spool was emptied, and how much of it is acknowledged has to say so before the next line is in
        it, or that line would count as acknowledged and never be sent."""
        if self.stale_ack:
            try:
                self._write(self.dir / "acked", "0")
            except OSError as exc:
                raise SpoolError(f"cannot write what is acknowledged: {exc}") from exc
            self.stale_ack = False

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
