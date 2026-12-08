"""The gateway's spool survives a crash in the middle of compaction (ADR-0021 §4)."""

import asyncio
import time

from agentrel_gateway import spool as sp
from agentrel_gateway.spool import Record, Spool


def rec(seq: int) -> Record:
    return Record("receipt", seq, f"sha256:{seq:064d}", {"payload": "x" * 200, "seq": seq})


def test_a_crash_between_truncating_and_resetting_the_ack_loses_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "COMPACT_AT_BYTES", 1)
    s = Spool(tmp_path)
    for i in range(1, 4):
        s.append(rec(i))
    records, offset = s.pending(100)
    assert [r.seq for r in records] == [1, 2, 3]

    s.ack(offset)  # everything acknowledged: the spool is emptied
    assert s.file.stat().st_size == 0
    # the state a crash leaves between emptying the spool and resetting its acknowledgement
    (tmp_path / "acked").write_text(str(offset))

    s = Spool(tmp_path)  # the restarted gateway
    assert s.head() == (3, f"sha256:{3:064d}")
    for i in range(4, 9):  # more than the old offset, so a stale ack would land mid-line
        s.append(rec(i))
    records, _ = s.pending(100)
    assert [r.seq for r in records] == [4, 5, 6, 7, 8]


def test_only_flushed_records_are_pending_and_a_restart_keeps_what_was_written(tmp_path):
    s = Spool(tmp_path)
    s.append(rec(1))
    offset = s.write(rec(2))  # written, not yet flushed
    assert [r.seq for r in s.pending(100)[0]] == [1]
    asyncio.run(s.flushed(offset))
    assert [r.seq for r in s.pending(100)[0]] == [1, 2]
    s.write(rec(3))
    s = Spool(tmp_path)  # a restart flushes what the last process wrote before shipping it
    assert [r.seq for r in s.pending(100)[0]] == [1, 2, 3]


def test_a_cancelled_waiter_does_not_cancel_the_shared_flush(tmp_path, monkeypatch):
    s = Spool(tmp_path)
    real = s._fsync
    monkeypatch.setattr(s, "_fsync", lambda: (time.sleep(0.05), real())[1])

    async def main():
        a = asyncio.create_task(s.flushed(s.write(rec(1))))
        b = asyncio.create_task(s.flushed(s.write(rec(2))))
        await asyncio.sleep(0.01)
        a.cancel()
        await b
        assert s.durable == s.size

    asyncio.run(main())
