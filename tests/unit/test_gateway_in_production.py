"""What happens to the gateway while it runs for long (ADR-0072): the disk is full for a while, a tool hangs,
a shared folder goes away. The disk is really full: a process can be told how large its files may become, and
the system then writes a part of a line and refuses the rest."""

import asyncio
import contextlib
import functools
import json
import logging
import os
import re
import resource
import socket
import subprocess
import sys
import time

import httpx
import pytest
from agentrel_gateway import logs, metrics, room
from agentrel_gateway import spool as sp
from agentrel_gateway.app import create_app
from agentrel_gateway.config import ConfigError
from agentrel_gateway.service import ToolGateway
from agentrel_gateway.spool import Record, Spool, SpoolError
from agentrel_guardrails import receipts as rc

from tests.support.waits import WAIT_S, soon
from tests.unit.archive import agent
from tests.unit.archive import office as archive
from tests.unit.office import AGENTS, POLICY, ask, last_receipt, office
from tests.unit.test_gateway import run

LOST = httpx.ReadTimeout("no answer")
METRICS = "metrics-token-0123456789"


class Disk:
    """The files of this process can become this large and no larger, until `room`."""

    def full(self, at: int = 0) -> None:
        resource.setrlimit(resource.RLIMIT_FSIZE, (at, resource.getrlimit(resource.RLIMIT_FSIZE)[1]))

    def room(self) -> None:
        hard = resource.getrlimit(resource.RLIMIT_FSIZE)[1]
        resource.setrlimit(resource.RLIMIT_FSIZE, (hard, hard))


disk = Disk()


def small_disk(test):
    """There is room again when the test is over, and not after a fixture: pytest writes its result before."""

    @functools.wraps(test)
    def go(*args, **kwargs):
        try:
            return test(*args, **kwargs)
        finally:
            disk.room()

    return go


def heads(who: str = "writer", session: str = "s-1") -> dict[str, str]:
    return {"Authorization": f"Bearer {AGENTS[who]}", "X-Session-Id": session}


def said(a) -> tuple[int, str, str]:
    e = json.loads(a.body)["error"]
    return a.status, e["code"], e["message"]


def signed(gw: ToolGateway) -> list[dict]:
    """Every receipt on the disk, in a chain without a gap."""
    out, prev = [], None
    for r in gw.spool.pending(10_000)[0]:
        o = rc.open_envelope(r.envelope, {"office-gw/1": gw.chain.key.public_key()})
        if r.kind == "receipt":
            assert (o.payload["seq"], o.payload["prev"]) == (len(out) + 1, prev)
            prev = o.digest
            out.append(dict(o.payload))
    return out


def served(gw: ToolGateway) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(gw, background=False)), base_url="http://gw"
    )


# ------------------------------------------------------------------ the disk is full for a while


@small_disk
def test_half_a_line_is_taken_back(tmp_path):
    def rec(seq: int) -> Record:
        return Record("receipt", seq, f"sha256:{seq}", {"x": "y" * 3000 * seq})

    s = Spool(tmp_path)
    s.append(rec(1))
    disk.full(s.size + 100)
    for _ in range(2):
        with pytest.raises(SpoolError, match="cannot write the spool"):
            s.write(rec(2))
    disk.room()
    assert s.failed is None and s.file.stat().st_size == s.size
    s.append(rec(2))
    assert [r.seq for r in s.pending(10)[0]] == [1, 2]


@small_disk
def test_half_a_line_that_cannot_be_taken_back_needs_a_restart(tmp_path, monkeypatch):
    s = Spool(tmp_path)
    s.append(Record("receipt", 1, "sha256:1", {"x": "y"}))
    disk.full(s.size + 100)
    monkeypatch.setattr(
        sp.os, "ftruncate", lambda *_: (_ for _ in ()).throw(OSError(5, "Input/output error"))
    )
    with pytest.raises(SpoolError):
        s.write(Record("receipt", 2, "sha256:2", {"x": "y" * 9000}))
    disk.room()
    assert s.failed is not None
    with pytest.raises(SpoolError, match="half a line"):  # or it would stand behind the half
        s.write(Record("receipt", 2, "sha256:2", {"x": "y"}))
    again = Spool(tmp_path)  # a start sets the half aside
    again.append(Record("receipt", 2, "sha256:2", {"x": "y"}))
    assert [r.seq for r in again.pending(10)[0]] == [1, 2]


@run
async def test_a_flush_needs_no_new_file(tmp_path):
    """Too many open files is over as soon as some calls end. A flush that failed is for good."""
    s = Spool(tmp_path)
    at = s.write(Record("receipt", 1, "sha256:1", {"x": ""}))
    await asyncio.to_thread(int)  # its thread is there already
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (3, hard))
    try:
        with pytest.raises(OSError, match="Too many open files"):
            (tmp_path / "spool.jsonl").open()
        await s.flushed(at)
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
    assert s.failed is None and s.durable == at


@small_disk
@run
async def test_what_the_tool_did_while_the_disk_was_full_is_signed_when_there_is_room(tmp_path, monkeypatch):
    gw, shop = office(tmp_path, monkeypatch)
    shop.fails = lambda *_: disk.full(100)  # full once the mail is on its way
    a = await gw.call("send_mail", {"to": "b@x.test"}, heads())
    status, code, message = said(a)
    assert (status, code) == (503, "gateway_stopped") and message.startswith("the call was sent")
    assert shop.count("send_mail") == 1

    status, code, message = said(await gw.call("send_mail", {"to": "c@x.test"}, heads()))
    assert (status, code) == (503, "gateway_stopped") and message.endswith("this call was not made")
    await gw.write_again()  # still full
    assert (gw.health()["status"], gw.health()["unsigned"]) == ("stopped", 1) and not gw.needs_restart
    assert shop.count("send_mail") == 1

    disk.room()
    shop.fails = lambda *_: None
    await gw.write_again()
    assert (gw.health()["status"], gw.health()["unsigned"]) == ("ok", 0) and not gw.intents.pending()
    late = signed(gw)[-1]
    # what really came of it, and not "outcome unknown"
    assert late["upstream"]["status"] == 200 and "unknown" not in late["upstream"]
    assert "after the call: it could not be written before" in late["reason"]
    assert await ask(gw, "s-1", "send_mail", to="c@x.test") == "ok" and len(signed(gw)) == 2


@small_disk
@run
async def test_a_call_that_could_not_be_written_down_was_not_made_and_does_not_count(tmp_path, monkeypatch):
    gw, shop = office(tmp_path, monkeypatch)
    ten = [f"p{i}@x.test" for i in range(10)]  # all that a day has
    disk.full()
    a = await gw.call("send_mail", {"to": ten}, heads())
    assert said(a)[1] == "gateway_stopped" and said(a)[2].endswith("this call was not made")
    disk.room()
    await gw.write_again()
    assert shop.done == [] and not gw.intents.pending()
    assert await ask(gw, "s-1", "send_mail", to=ten) == "ok"
    assert await ask(gw, "s-1", "send_mail", to="q@x.test") == "total:mails"


@small_disk
@run
async def test_a_full_disk_at_the_intent_gives_the_total_back(tmp_path, monkeypatch):
    """The session and its total fit in, and the call itself does not."""
    gw, shop = office(tmp_path, monkeypatch)
    real = gw.intents.open

    def full(*a):
        disk.full()
        try:
            real(*a)
        finally:
            disk.room()

    monkeypatch.setattr(gw.intents, "open", full)
    assert await ask(gw, "s-1", "send_mail", to=["a@x.test"] * 10) == "gateway_stopped"
    monkeypatch.setattr(gw.intents, "open", real)
    await gw.write_again()
    assert shop.done == [] and await ask(gw, "s-1", "send_mail", to=["b@x.test"] * 10) == "ok"


@small_disk
@run
async def test_a_refusal_that_could_not_be_written_down_is_no_call_that_was_sent(tmp_path, monkeypatch):
    gw, shop = office(tmp_path, monkeypatch)
    real = gw.spool.write

    def write(record):
        disk.full()
        return real(record)

    monkeypatch.setattr(gw.spool, "write", write)
    a = await gw.call("send_mail", {"to": "a@x.test", "colour": "red"}, heads())  # the policy knows no colour
    assert said(a)[1] == "gateway_stopped" and said(a)[2].endswith("this call was not made")
    monkeypatch.setattr(gw.spool, "write", real)
    disk.room()
    await gw.write_again()
    (late,) = signed(gw)
    assert late["decision"] == "BLOCK" and "could not be written before" in late["reason"] and shop.done == []


@small_disk
@run
async def test_a_limit_is_not_used_up_by_a_call_that_was_not_made(tmp_path, monkeypatch):
    """Nor in what the gateway remembers, when the session's file could not be written."""
    once = {"send_mail": {"authentication": "none", "rate_limit": {"max": 1, "per": "session"}}}
    gw, shop = office(tmp_path, monkeypatch, {"id": "office", "tools": {**POLICY["tools"], **once}})
    disk.full()
    assert await ask(gw, "s-1", "send_mail", to="a@x.test") == "gateway_stopped"
    disk.room()
    await gw.write_again()
    assert await ask(gw, "s-1", "send_mail", to="a@x.test") == "ok"
    assert await ask(gw, "s-1", "send_mail", to="a@x.test") == "rate_limit"
    assert shop.count("send_mail") == 1


@run
async def test_a_call_does_not_leave_when_the_disk_fails_for_another_one(tmp_path, monkeypatch):
    gw, shop = office(tmp_path, monkeypatch)
    real = gw.intents.open

    def meanwhile(*a):
        real(*a)
        gw._stop(SpoolError("cannot write the spool: another call found out"))

    monkeypatch.setattr(gw.intents, "open", meanwhile)
    assert await ask(gw, "s-1", "send_mail", to=["a@x.test"] * 10) == "gateway_stopped"
    assert shop.done == [] and not gw.intents.pending()  # or a start would sign a call that may be done
    monkeypatch.setattr(gw.intents, "open", real)
    await gw.write_again()
    assert await ask(gw, "s-1", "send_mail", to=["b@x.test"] * 10) == "ok"


@run
async def test_the_gateway_comes_back_only_when_everything_a_call_needs_can_be_written(tmp_path, monkeypatch):
    gw, _ = office(tmp_path, monkeypatch)
    gw.intents.dir.chmod(0o500)
    try:
        if os.access(gw.intents.dir, os.W_OK):
            pytest.skip("this user writes everywhere")
        assert await ask(gw, "s-1", "send_mail", to="a@x.test") == "gateway_stopped"
        for _ in range(3):  # the spool itself could be written, and a call would stop it again
            await gw.write_again()
        assert gw.health()["status"] == "stopped" and gw.chain.seq == 0
    finally:
        gw.intents.dir.chmod(0o700)
    await gw.write_again()
    assert await ask(gw, "s-1", "send_mail", to="a@x.test") == "ok"
    assert not list(tmp_path.rglob("*.tmp"))


@small_disk
@run
async def test_an_agent_over_mcp_hears_whether_its_call_was_made(tmp_path, monkeypatch):
    gw, _ = archive(tmp_path, monkeypatch)
    real = gw.spool.write

    def write(record):
        disk.full()
        return real(record)

    async with agent(gw) as c:
        await c.list_tools()
        monkeypatch.setattr(gw.spool, "write", write)
        for heard in ("the call was sent", "this call was not made"):
            r = await c.call_tool("delete_folders", {"team": "hr"})  # as a result: the model reads those
            assert r.is_error and r.structured_content["error"]["code"] == "gateway_stopped"
            assert heard in r.content[0].text
        assert len((await c.list_tools()).tools) == 4  # that needs no receipt


@small_disk
@run
async def test_a_lost_answer_on_a_full_disk_is_still_looked_up(tmp_path, monkeypatch):
    gw, shop = office(tmp_path, monkeypatch)

    def fails(tool, args):
        shop.done.append((tool, args))
        disk.full()
        return LOST

    shop.fails = fails
    a = await gw.call("send_once", {"to": "a@x.test", "key": "k-1"}, heads())
    assert said(a)[2].startswith("the call was sent") and gw.unresolved.count() == 0
    disk.room()
    await gw.write_again()
    first = last_receipt(gw)
    assert first["upstream"]["unknown"] is True and gw.unresolved.count() == 1  # listed, then signed
    assert (await gw.reconcile())["committed"] == 1
    assert (last_receipt(gw)["reconciles"], last_receipt(gw)["outcome"]) == (first["receipt_id"], "committed")
    assert gw.health()["status"] == "ok" and shop.count("send_once") == 1


@small_disk
@run
async def test_a_call_that_ends_while_the_gateway_comes_back_is_signed_too(tmp_path, monkeypatch):
    gw, shop = office(tmp_path, monkeypatch)
    go = asyncio.Event()
    shop.fails = lambda tool, _: soon(go.wait()) if tool == "move" else None
    slow = asyncio.create_task(gw.call("move", {"items": [{"quantity": 1}]}, heads(session="s-2")))
    while not gw.under_way:
        await asyncio.sleep(0.001)
    disk.full()
    assert await ask(gw, "s-1", "delete_file", path="/a") == "gateway_stopped"
    disk.room()
    real = gw.spool._fsync

    def flush():
        time.sleep(0.2)
        real()

    monkeypatch.setattr(gw.spool, "_fsync", flush)
    back = asyncio.create_task(gw.write_again())
    while gw.spool._flush is None:
        await asyncio.sleep(0.001)
    # its answer comes when the gateway has signed that it is back and has not taken a call again
    shop.fails = lambda *_: None
    go.set()
    a = await slow
    await back
    if a.status != 200:
        assert said(a)[2].startswith("the call was sent") and gw.health()["status"] == "stopped"
        await gw.write_again()
    assert (gw.health()["status"], gw.health()["unsigned"]) == ("ok", 0)
    assert [p["tool"] for p in signed(gw)] == ["move"] and not gw.intents.pending()


@small_disk
@run
async def test_an_agent_that_leaves_does_not_keep_the_gateway_stopped(tmp_path, monkeypatch):
    gw, shop = office(tmp_path, monkeypatch)

    def fails(*_):
        disk.full()
        return LOST

    shop.fails = fails
    held = asyncio.Event()
    real = gw._sign

    async def sign(*a):
        held.set()
        await asyncio.sleep(10)
        return await real(*a)

    monkeypatch.setattr(gw, "_sign", sign)
    task = asyncio.create_task(gw.call("send_once", {"to": "a@x.test", "key": "k-1"}, heads()))
    await soon(held.wait())
    assert gw.unlisted
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    disk.room()
    await gw.write_again()
    assert gw.health()["status"] == "ok" and not gw.unlisted
    assert len(gw.intents.pending()) == 1  # as before: a start signs it


@run
async def test_only_a_restart_helps_after_a_flush_that_failed(tmp_path, monkeypatch):
    gw, shop = office(tmp_path, monkeypatch)
    real = gw.spool._fsync
    monkeypatch.setattr(gw.spool, "_fsync", lambda: (_ for _ in ()).throw(OSError(5, "Input/output error")))
    assert await ask(gw, "s-1", "send_mail", to="a@x.test") == "gateway_stopped"
    monkeypatch.setattr(gw.spool, "_fsync", real)
    await gw.write_again()
    async with served(gw) as c:
        assert (await c.get("/live")).status_code == 503 and (await c.get("/ready")).status_code == 503
        assert (await c.get("/health")).json()["needs_restart"] is True
    assert await ask(gw, "s-1", "send_mail", to="b@x.test") == "gateway_stopped"
    assert shop.count("send_mail") == 1


def test_a_spool_whose_acknowledgement_could_not_be_reset_loses_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "COMPACT_AT_BYTES", 1)
    s = Spool(tmp_path)
    s.append(Record("receipt", 1, "sha256:1", {"x": "y" * 300}))
    real = s._write

    def write(path, text):
        if path.name == "acked" and text == "0":
            raise OSError(28, "No space left on device")
        real(path, text)

    monkeypatch.setattr(s, "_write", write)
    with pytest.raises(SpoolError):
        s.ack(s.pending(10)[1])
    assert s.backlog() == 0
    with pytest.raises(SpoolError):  # or it would count as acknowledged, and never be sent
        s.write(Record("receipt", 2, "sha256:2", {"x": ""}))
    monkeypatch.setattr(s, "_write", real)
    s.append(Record("receipt", 2, "sha256:2", {"x": ""}))
    assert [r.seq for r in s.pending(10)[0]] == [2]


@run
async def test_a_shared_folder_that_cannot_be_read_now_says_nothing_about_the_session(tmp_path, monkeypatch):
    monkeypatch.setenv("USER_KEY", "a-key-for-both-gateways")
    gw, shop = office(tmp_path, monkeypatch, shared_dir="shared", user_key="env:USER_KEY")
    assert await ask(gw, "s-1", "send_once", to="a@x.test", key="k") == "ok"
    (file,) = gw.remembered.dir.glob("*.json")
    file.chmod(0)
    if _readable(file):
        pytest.skip("this user reads every file")
    assert await ask(gw, "s-1", "send_mail", to="b@x.test") == "sessions_unavailable"
    file.chmod(0o600)
    assert await ask(gw, "s-1", "send_mail", to="b@x.test") == "ok"  # it was not taken for a lost past
    file.write_text("{")
    await ask(gw, "s-1", "send_mail", to="c@x.test")
    assert gw.sessions[("writer", "s-1")].known is False  # and this one is


def _readable(file) -> bool:
    with contextlib.suppress(OSError):
        file.read_bytes()
        return True
    return False


# ------------------------------------------------------------------ whether to send it calls


@run
async def test_ready_and_live_when_the_shared_folder_goes_away(tmp_path, monkeypatch):
    monkeypatch.setenv("USER_KEY", "a-key-for-both-gateways")
    gw, _ = office(tmp_path, monkeypatch, shared_dir="shared", user_key="env:USER_KEY")
    async with served(gw) as c:
        assert (await c.get("/ready")).json() == {"status": "ok"}
        (tmp_path / "shared").rename(tmp_path / "away")
        assert (await c.get("/ready")).status_code == 200  # the answer of a moment ago
        gw._there = (0.0, True)
        r = await c.get("/ready")
        assert (r.status_code, r.json()) == (503, {"status": "sessions_unavailable"})
        h = await c.get("/health")
        assert (h.status_code, h.json()["status"]) == (503, "sessions_unavailable")
        assert (await c.get("/live")).status_code == 200  # a restart would not bring it back
        (tmp_path / "away").rename(tmp_path / "shared")
        gw._there = (0.0, True)
        assert (await c.get("/ready")).status_code == 200


@run
async def test_a_signer_that_is_away_is_no_reason_for_a_restart(tmp_path, monkeypatch):
    gw, _ = office(tmp_path, monkeypatch)
    gw.no_signer = "away"
    async with served(gw) as c:
        assert (await c.get("/ready")).json() == {"status": "no_signer"}
        assert (await c.get("/live")).status_code == 200


# ------------------------------------------------------------------ a tool that hangs


def two_servers(**limits) -> dict:
    """The mails go to one server, and the files to another."""
    each = {"method": "POST", "body": "arguments"}
    return {
        "upstreams": {
            "mail": {"url": "http://mail", "max_calls": limits.get("mail", 200)},
            "files": {"url": "http://files", "max_calls": limits.get("files", 200)},
        },
        "tools": {
            "send_mail": {"upstream": "mail", "path": "/send_mail", **each},
            "delete_file": {"upstream": "files", "path": "/delete_file", **each},
        },
        "max_calls": limits.get("all", 500),
    }


async def hanging(gw: ToolGateway, shop, n: int) -> tuple[asyncio.Event, list[asyncio.Task]]:
    go = asyncio.Event()

    async def wait() -> None:
        await soon(go.wait())

    shop.fails = lambda tool, _: wait() if tool == "send_mail" else None
    sent = [asyncio.create_task(ask(gw, f"h-{i}", "send_mail", to="a@x.test")) for i in range(n)]
    while len(gw.under_way) < n:
        await asyncio.sleep(0.001)
    return go, sent


@run
async def test_a_tool_that_hangs_does_not_take_the_room_of_the_others(tmp_path, monkeypatch, caplog):
    gw, shop = office(tmp_path, monkeypatch, **two_servers(mail=3))
    go, sent = await hanging(gw, shop, 3)
    with caplog.at_level(logging.WARNING):
        for _ in range(5):
            async with asyncio.timeout(5):  # at once, and not when the others are over
                a = await gw.call("send_mail", {"to": "late@x.test"}, heads())
            assert a.headers["retry-after"] == "1" and said(a)[1] == "too_many_calls"
            assert "tool server mail" in said(a)[2] and "this call was not made" in said(a)[2]
    assert len([r for r in caplog.records if "max_calls" in r.getMessage()]) == 1  # and not one for each
    assert await ask(gw, "s-1", "delete_file", path="/a") == "ok"
    async with served(gw) as c:
        assert (await c.get("/ready")).status_code == 200
    go.set()
    assert await asyncio.gather(*sent) == ["ok"] * 3
    # 3 of 10 are used, and nothing of those that were refused: so 7 more fit in
    assert await ask(gw, "s-1", "send_mail", to=[f"p{i}@x.test" for i in range(7)]) == "ok"
    assert gw.room.under_way.total() == 0 and "late@x.test" not in str(shop.done)


@run
async def test_the_gateway_has_a_limit_of_its_own(tmp_path, monkeypatch):
    gw, shop = office(tmp_path, monkeypatch, **two_servers(all=2))
    go, sent = await hanging(gw, shop, 2)
    a = await gw.call("delete_file", {"path": "/a"}, heads())
    assert said(a)[1] == "too_many_calls" and "the gateway has" in said(a)[2]
    go.set()
    await asyncio.gather(*sent)
    assert await ask(gw, "s-1", "delete_file", path="/a") == "ok"


@run
async def test_an_agent_over_mcp_hears_that_there_is_no_room(tmp_path, monkeypatch):
    gw, _ = archive(tmp_path, monkeypatch)
    with gw.room.taken(gw._server("list_badges")):
        gw.room.each = dict.fromkeys(gw.room.each, 1)
        async with agent(gw) as c:
            r = await c.call_tool("list_badges", {"floor": "3"})
    assert r.is_error and r.structured_content["error"]["code"] == "too_many_calls"
    assert "this call was not made" in r.content[0].text


@run
async def test_an_mcp_server_and_an_upstream_of_one_name_have_room_of_their_own(tmp_path, monkeypatch):
    gw, _ = archive(tmp_path, monkeypatch, upstreams={"archive": {"url": "http://archive", "max_calls": 7}})
    assert gw._server("list_badges") == "archive (mcp)"
    assert gw.room.each == {"archive": 7, "archive (mcp)": 200}


def test_a_process_asks_for_the_files_it_may_open():
    code = (
        "import resource as r, logging; from agentrel_gateway import room; logging.basicConfig()\n"
        "r.setrlimit(r.RLIMIT_NOFILE, (64, {hard})); room.allow_files({calls})\n"
        "print(r.getrlimit(r.RLIMIT_NOFILE)[0])"
    )

    def go(hard: int, calls: int) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-c", code.format(hard=hard, calls=calls)], capture_output=True, text=True
        )

    enough, few = go(2000, 500), go(1000, 500)
    assert enough.stdout.strip() == "2000" and enough.stderr == ""
    assert few.stdout.strip() == "1000" and "lower `max_calls`" in few.stderr


# ------------------------------------------------------------------ what it counts

LINE = re.compile(r'^([a-z_]+)(\{(?:[a-z_]+="(?:[^"\\\n]|\\.)*",?)*\})? (-?[0-9.e+-]+)$')


def numbers(text: str) -> dict[str, float]:
    """Each line of the format, read strictly."""
    out: dict[str, float] = {}
    kinds: dict[str, str] = {}
    for line in text.splitlines():
        if line.startswith("# TYPE "):
            _, _, name, kind = line.split(" ")
            assert name not in kinds
            kinds[name] = kind
        elif not line.startswith("# HELP "):
            m = LINE.match(line)
            assert m, line
            name = re.sub(r"_(bucket|sum|count)$", "", m[1]) if m[1] not in kinds else m[1]
            assert name in kinds, line
            assert m[1] + (m[2] or "") not in out, line
            out[m[1] + (m[2] or "")] = float(m[3])
    assert text.endswith("\n")
    return out


def calls(n: dict[str, float], tool: str) -> dict[str, float]:
    got = {}
    for k, v in n.items():
        if k.startswith(f'agentrel_gateway_calls_total{{gen_ai_tool_name="{tool}"'):
            m = re.search(r'outcome="(\w+)",error_type="(\w*)"', k)
            assert m
            got[m[1] + (f":{m[2]}" if m[2] and m[1] == "error" else "")] = v
    return got


@run
async def test_the_metrics_say_what_became_of_the_calls_and_nothing_of_what_was_in_them(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("METRICS", METRICS)
    gw, shop = office(tmp_path, monkeypatch, metrics={"token": "env:METRICS"}, **two_servers(files=1))
    said_by_tool = iter([None, httpx.Response(500), httpx.Response(202, json={}), LOST])
    shop.fails = lambda *_: next(said_by_tool)
    for _ in range(4):
        await ask(gw, "session-of-ann", "send_mail", to="ann@x.test")
    shop.fails = lambda *_: None
    await ask(gw, "session-of-ann", "send_mail", to=["ann@x.test"] * 9)  # over the day's total
    with gw.room.taken("files"):
        await ask(gw, "session-of-ann", "delete_file", path="/ann")
    for i in range(3):
        await ask(gw, "session-of-ann", f"made_up_{i}")

    async with served(gw) as c:
        assert (await c.get("/metrics")).status_code == 401
        assert (await c.get("/metrics", headers=heads())).status_code == 401
        r = await c.get("/metrics", headers={"Authorization": f"Bearer {METRICS}"})
    assert r.headers["content-type"].startswith("text/plain; version=0.0.4")
    n = numbers(r.text)
    assert calls(n, "send_mail") == {
        "ok": 1,
        "tool_error": 1,
        "open": 1,
        "error:upstream_timeout": 1,
        "refused": 1,
    }
    assert calls(n, "delete_file") == {"error:too_many_calls": 1}
    assert calls(n, "_OTHER") == {"refused": 3} and "made_up" not in r.text
    whole = "agentrel_gateway_call_duration_seconds"
    assert n[f'{whole}_count{{gen_ai_tool_name="send_mail"}}'] == 5
    assert n[f'{whole}_bucket{{gen_ai_tool_name="send_mail",le="+Inf"}}'] == 5
    # only those that went out, and it cannot be more than the agent waited
    tool = "agentrel_gateway_tool_duration_seconds"
    assert n[f'{tool}_count{{gen_ai_tool_name="send_mail"}}'] == 4
    assert (
        n[f'{tool}_sum{{gen_ai_tool_name="send_mail"}}'] < n[f'{whole}_sum{{gen_ai_tool_name="send_mail"}}']
    )
    rises = [v for k, v in n.items() if k.startswith(f'{whole}_bucket{{gen_ai_tool_name="send_mail"')]
    assert rises == sorted(rises) and len(rises) == 16
    assert n["agentrel_gateway_ready"] == 1 and n["agentrel_gateway_receipts_total"] == gw.chain.seq
    assert n["process_open_fds"] > 0 and n['agentrel_gateway_calls_max{server="files"}'] == 1
    assert "ann" not in r.text and not any(t in r.text for t in AGENTS.values())


@run
async def test_there_are_no_metrics_unless_somebody_asks_for_them(tmp_path, monkeypatch):
    gw, _ = office(tmp_path, monkeypatch)
    async with served(gw) as c:
        assert (await c.get("/metrics", headers={"Authorization": "Bearer "})).status_code == 404


def test_the_agent_does_not_read_the_metrics(tmp_path, monkeypatch):
    monkeypatch.setenv("METRICS", AGENTS["writer"])
    with pytest.raises(ConfigError, match="metrics.token"):
        office(tmp_path, monkeypatch, metrics={"token": "env:METRICS"})


def test_a_log_line_is_one_object_whatever_is_in_it():
    form = logs.Json("gw-1")
    try:
        raise ValueError("a\nb")
    except ValueError:
        record = logging.LogRecord("x", logging.ERROR, "f", 1, "said %s", ('"q"\nü',), sys.exc_info())
    line = form.format(record)
    assert "\n" not in line
    got = json.loads(line)
    assert (got["msg"], got["level"], got["gateway_id"]) == ('said "q"\nü', "ERROR", "gw-1")
    assert "ValueError" in got["exc"] and got["ts"].endswith("+00:00")


def test_room_counts_a_call_that_fails_as_over():
    r = room.Room(1, {})
    with contextlib.suppress(RuntimeError), r.taken("a"):
        raise RuntimeError
    assert r.full("a") is None


def test_a_label_can_hold_every_character():
    assert metrics._line("a", 1, b='x"y\\z\n') == 'a{b="x\\"y\\\\z\\n"} 1'


def until_it_answers(p: subprocess.Popen, url: str) -> None:
    ends = time.monotonic() + WAIT_S
    while p.poll() is None and time.monotonic() < ends:
        with contextlib.suppress(httpx.TransportError):
            assert httpx.get(f"{url}/ready").json() == {"status": "ok"}
            return
        time.sleep(0.1)
    why = f"no answer within {WAIT_S:g} s" if p.returncode is None else f"it ended with {p.returncode}"
    p.kill()
    pytest.fail(f"the gateway did not start, {why}:\n{p.communicate()[1]}")


def test_every_line_of_a_running_gateway_is_json_and_none_has_what_a_tool_was_asked(tmp_path, monkeypatch):
    here, _ = office(tmp_path, monkeypatch, logs="json", upstreams={"office": {"url": "http://127.0.0.1:9"}})
    here.spool._held.close()  # this one only wrote the files, and two do not get one folder
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    serve = [sys.executable, "-m", "agentrel_gateway", "serve", "--config", str(tmp_path / "gateway.yaml")]
    p = subprocess.Popen([*serve, "--port", str(port)], stderr=subprocess.PIPE, text=True)
    try:
        url = f"http://127.0.0.1:{port}"
        until_it_answers(p, url)
        asked = {"json": {"arguments": {"key": "of-ann"}}, "headers": heads(), "timeout": WAIT_S}
        r = httpx.post(f"{url}/tools/find_mail", **asked)
        assert r.status_code == 502
    finally:
        p.terminate()
        err = p.communicate(timeout=WAIT_S)[1]
    lines = [json.loads(line) for line in err.splitlines()]
    assert {"uvicorn.error", "uvicorn.access", "agentrel_gateway"} <= {x["logger"] for x in lines}
    assert "of-ann" not in err


def test_the_library_that_calls_the_tools_writes_no_addresses():
    code = (
        "import logging; from agentrel_gateway import logs; logs.configure('text', 'g')\n"
        "logging.getLogger('httpx').info('GET http://x/?key=of-ann'); logging.getLogger('x').info('seen')"
    )
    err = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True).stderr
    assert "seen" in err and "of-ann" not in err
