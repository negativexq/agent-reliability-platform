"""ADR-0046: the gateways of one agent share what a session did in PostgreSQL. The races are between real
processes, and the outages are real ones: connections the server ends, and a database nobody reaches."""

import asyncio
import json
import multiprocessing
import time
from decimal import Decimal

import httpx
import psycopg
import pytest
from agentrel_gateway import shared_db
from agentrel_gateway.app import create_app
from agentrel_gateway.boundary import forward
from agentrel_gateway.config import ConfigError, KeyProof
from agentrel_gateway.proof import BadProof, ProofChecker
from agentrel_gateway.remembered import Past, SessionBusy, StateUnavailable
from agentrel_gateway.shared_db import SharedDb
from agentrel_guardrails import SessionState, load_policy
from agentrel_guardrails import receipts as rc

import tests.unit.archive as archive
import tests.unit.test_gateway_earlier_calls as work
import tests.unit.test_gateway_proof as dpop
from tests.conftest import DB_OK, TEST_DB
from tests.support.waits import WAIT_S
from tests.unit.office import ask, last_receipt, office
from tests.unit.test_gateway import call, receipts, reset, run
from tests.unit.test_gateway_mcp import env, helpdesk, make  # noqa: F401 - fixtures
from tests.unit.test_gateway_shared import POLICY, REFUND, VERIFY

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not DB_OK, reason="PostgreSQL not reachable (run `make db`)"),
]
fork = multiprocessing.get_context("spawn")
URL = TEST_DB.replace("+psycopg", "")
HOST, PORT = psycopg.conninfo.conninfo_to_dict(URL)["host"], psycopg.conninfo.conninfo_to_dict(URL)["port"]
TABLES = ("sessions", "proofs", "stores", "totals")


def sql(text: str, *args) -> list:
    with psycopg.connect(URL, autocommit=True) as c:
        done = c.execute(text, args)
        return done.fetchall() if done.description else []


@pytest.fixture(autouse=True)
def empty():
    for t in TABLES:
        sql(f"DROP TABLE IF EXISTS agentrel_gateway_{t}")


@pytest.fixture
def pair(env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CS_USER_KEY", "a-key-for-both-gateways")
    monkeypatch.setenv("CS_SHARED_DB", URL)

    def go(n: int = 2, **kw):
        own = {"shared_db": "env:CS_SHARED_DB", "user_key": "env:CS_USER_KEY", **kw}
        return [make(env, **{"spool_dir": str(env["dir"] / f"spool-{i}"), **own})[0] for i in range(n)]

    return go


def db(agent: str = "pay", idle: float = 3600, url: str = URL) -> SharedDb:
    return SharedDb(url, agent, load_policy(POLICY), idle)


@run
async def test_a_copy_on_another_machine_says_what_became_of_the_work(tmp_path, monkeypatch):
    """ADR-0070: started at the first gateway, ended there, and the agent asks at the second."""
    monkeypatch.setenv("CS_USER_KEY", "a-key-for-both-gateways")
    monkeypatch.setenv("CS_SHARED_DB", URL)
    both = {"shared_db": "env:CS_SHARED_DB", "user_key": "env:CS_USER_KEY"}
    one, store = work.shop(tmp_path / "1", monkeypatch, **both)
    two, _ = archive.office(tmp_path / "2", monkeypatch, store, work.ASKS, **both)
    try:
        await work.start(one)
        assert [c["outcome"] for c in await work.asks(two)] == ["not known yet"]
        store.work["w-1"] = [archive.ended(work.READY)]
        assert await work.later(one) == ["committed"]
        (c,) = await work.asks(two)
        assert c["outcome"] == "done" and c["result"] == work.READY and c["arguments"] == work.FLOOR
        assert await work.asks(two, name="b") == [] and one.earlier.mine == {}
        assert [c["outcome"] for c in await work.asks(one)] == ["done"]
    finally:
        await one.shared_db.close()
        await two.shared_db.close()


async def pay(d: SharedDb, sid: str, **kw) -> bool:
    """One call of a tool that a session may call once: whether it was the first."""
    async with d.turn("cred", sid) as turn:
        if turn.past.guard.calls.get("pay"):
            return False
        await asyncio.sleep(kw.get("think", 0))
        await turn.save(Past(SessionState(calls={"pay": [time.time()]})))
    return True


def error(answer) -> dict:
    return json.loads(answer.body)["error"]


@run
async def test_what_a_session_did_at_one_gateway_counts_at_the_other(pair):
    a, b = pair()
    await reset("db-1", "legacy")
    for gw in (a, b):
        assert (await call(gw, "db-1", "verify_customer", VERIFY)).status == 200
    assert (await call(a, "db-1", "execute_refund", REFUND)).status == 200
    second = await call(b, "db-1", "execute_refund", {**REFUND, "idempotency_key": "idem-0002"})
    assert second.status == 403 and error(second)["rule"] == "rate_limit"
    assert (await call(a, "db-1", "verify_customer", VERIFY)).status == 200
    assert (await call(b, "db-1", "verify_customer", VERIFY)).status == 403
    # no argument, no answer and no session id is in the database
    text = str(sql("SELECT * FROM agentrel_gateway_sessions"))
    assert "execute_refund" in text and not any(x in text for x in ("C-1001", "4321", "ORD-100", "db-1"))
    # both name the same store, a third with another agent name another one
    (c,) = pair(1, agent="somebody-else", spool_dir=str(a.config.base_dir / a.config.spool_dir) + "-c")
    ids = []
    for gw in (a, b, c):
        await gw.checkpoint()
        last = [r for r in gw.spool.pending(100)[0] if r.kind == "checkpoint"][-1]
        key = {gw.config.signing.key_id: gw.chain.key.public_key()}
        ids.append(rc.open_envelope(last.envelope, key).payload["sessions_in"])
    assert ids[0] == ids[1] != ids[2] and len(ids[0]) == 32


@run
async def test_calls_of_one_session_at_the_same_moment_are_decided_one_after_the_other(pair):
    a, b = pair()
    await reset("db-2", "legacy")
    for gw in (a, b):
        await call(gw, "db-2", "verify_customer", VERIFY)
    refunds = [call(gw, "db-2", "execute_refund", {**REFUND, "idempotency_key": f"idem-10{i}{j}"})
               for i, gw in enumerate((a, b)) for j in range(6)]  # fmt: skip
    assert sorted(x.status for x in await asyncio.gather(*refunds)) == [200] + [403] * 11


# ------------------------------------------------------------------ real processes


def _racer(start, results) -> None:
    async def go() -> None:
        d = db()
        await d.place()
        start.wait()
        for n in range(100):
            if await pay(d, f"s-{n}"):
                results.put(n)
        await d.close()

    asyncio.run(go())


def test_of_four_processes_one_makes_the_only_call_a_session_has():
    start, results = fork.Barrier(4, timeout=WAIT_S), fork.Queue()
    ps = [fork.Process(target=_racer, args=(start, results)) for _ in range(4)]
    for p in ps:
        p.start()
    got = [results.get(timeout=60) for _ in range(100)]
    for p in ps:
        p.join(30)
    assert [p.exitcode for p in ps] == [0] * 4 and results.empty()
    assert sorted(got) == list(range(100))
    # they made the tables together too, and one id
    assert len(sql("SELECT id FROM agentrel_gateway_stores")) == 1


def _hold(held) -> None:
    async def go() -> None:
        async with db().turn("cred", "s"):
            held.set()
            time.sleep(60)  # stopped inside a turn: it does not even answer its own event loop

    asyncio.run(go())


def test_a_gateway_that_does_not_let_go_does_not_stop_the_other(monkeypatch):
    monkeypatch.setattr(shared_db, "LOCK_WAIT_S", 0.2)
    held = fork.Event()
    p = fork.Process(target=_hold, args=(held,))
    p.start()
    assert held.wait(20)

    async def go() -> None:
        d = db()
        with pytest.raises(SessionBusy):
            await pay(d, "s")
        assert await pay(d, "another")  # only the session waits
        p.kill()  # and what it held goes with the process
        p.join()
        for _ in range(50):
            with pytest.MonkeyPatch.context() as m:
                m.setattr(shared_db, "LOCK_WAIT_S", 0.2)
                try:
                    assert await pay(d, "s")
                    return
                except SessionBusy:
                    await asyncio.sleep(0.05)
        raise AssertionError("the session stayed locked")

    asyncio.run(go())


# ------------------------------------------------------------------ the database is away


@run
async def test_without_the_database_no_call_goes_out_and_the_gateway_goes_on(pair, monkeypatch):
    port = await forward("127.0.0.1", 0, (HOST, int(PORT)))
    at = port.sockets[0].getsockname()[1]
    monkeypatch.setenv("CS_SHARED_DB", URL.replace(f":{PORT}/", f":{at}/"))
    (a,) = pair(1)
    await reset("db-3", "legacy")
    assert (await call(a, "db-3", "verify_customer", VERIFY)).status == 200
    signed = len(receipts(a))
    port.close()
    sql("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = current_database()"
        " AND pid <> pg_backend_pid() AND state = 'idle'")  # fmt: skip
    gone = await call(a, "db-3", "verify_customer", VERIFY)
    assert gone.status == 503 and error(gone)["code"] == "sessions_unavailable"
    assert "agentrel" not in error(gone)["message"]  # nor the account nor the host
    assert len(receipts(a)) == signed and a.broken is None
    back = await forward("127.0.0.1", at, (HOST, int(PORT)))
    # the call that did not go out was not counted: two are allowed
    assert (await call(a, "db-3", "verify_customer", VERIFY)).status == 200
    assert (await call(a, "db-3", "verify_customer", VERIFY)).status == 200
    assert (await call(a, "db-3", "verify_customer", VERIFY)).status == 403
    await a.shared_db.close()
    back.close()


@run
async def test_a_gateway_starts_without_the_database(pair, monkeypatch):
    monkeypatch.setenv("CS_SHARED_DB", "postgresql://nobody:nothing@127.0.0.1:9/none")
    (a,) = pair(1)
    assert await a.checkpoint()  # it signs, and does not say that it shares
    assert (await call(a, "db-4", "verify_customer", VERIFY)).status == 503


@run
async def test_a_gateway_whose_database_is_away_says_that_it_takes_no_calls(pair, monkeypatch):
    """ADR-0072: it answered "ok" and refused every call."""
    way = await forward("127.0.0.1", 0, (HOST, int(PORT)))
    at = way.sockets[0].getsockname()[1]
    monkeypatch.setenv("CS_SHARED_DB", URL.replace(f":{PORT}/", f":{at}/"))
    (a,) = pair(1)
    app = httpx.ASGITransport(app=create_app(a, background=False))
    async with httpx.AsyncClient(transport=app, base_url="http://gw") as c:

        async def says(path: str) -> tuple[int, str]:
            a._there = (0.0, True)  # as if its last answer were old
            r = await c.get(path)
            return r.status_code, r.json()["status"]

        assert await says("/ready") == (200, "ok")
        way.close()
        sql("SELECT pg_terminate_backend(%s)", a.shared_db.watch.info.backend_pid)
        assert await says("/ready") == await says("/health") == (503, "sessions_unavailable")
        assert await says("/live") == (200, "ok")
        back = await forward("127.0.0.1", at, (HOST, int(PORT)))
        assert await says("/ready") == (200, "ok")
        # a restart of the database ends the connection, and is over: that is no outage
        sql("SELECT pg_terminate_backend(%s)", a.shared_db.watch.info.backend_pid)
        assert await says("/ready") == (200, "ok")
    await a.shared_db.close()
    back.close()


@run
async def test_whether_the_database_is_there_does_not_wait_for_the_calls():
    d = db()
    for _ in range(shared_db.CONNECTIONS):
        await d.slots.acquire()
    async with asyncio.timeout(1):
        assert await d.there()
    await d.close()


@run
async def test_a_database_that_takes_no_changes_or_does_not_answer_is_not_there(monkeypatch):
    sql("DROP SCHEMA IF EXISTS a_copy CASCADE")
    sql("CREATE SCHEMA a_copy")
    sql("CREATE FUNCTION a_copy.pg_is_in_recovery() RETURNS bool LANGUAGE sql AS 'SELECT true'")
    d = db(url=URL + "?options=-csearch_path%3Da_copy,pg_catalog")
    try:
        assert await d.there() is False
    finally:
        await d.close()
        sql("DROP SCHEMA a_copy CASCADE")
    # one that takes the connection and then says nothing
    silent = await asyncio.start_server(lambda r, w: asyncio.sleep(30), "127.0.0.1", 0)
    monkeypatch.setattr(shared_db, "THERE_S", 0.3)
    d = db(url=URL.replace(f":{PORT}/", f":{silent.sockets[0].getsockname()[1]}/"))
    began = time.monotonic()
    assert await d.there() is False and time.monotonic() - began < 1
    silent.close()


@run
async def test_connections_the_server_ended_are_replaced():
    d = db()
    assert await pay(d, "one") and len(d.free) == 1
    sql("SELECT pg_terminate_backend(%s)", d.free[0].info.backend_pid)
    assert not await pay(d, "one")
    await d.close()


@run
async def test_a_commit_nobody_heard_of_may_count_and_is_not_forgotten(monkeypatch):
    """The call does not go out. Whether it counted is what the database says next time."""
    d, real = db(), psycopg.AsyncConnection.execute

    def losing(committed: bool):
        async def execute(self, query, *a, **kw):
            if query == "COMMIT":
                if committed:
                    await real(self, query)
                await self.close()
                raise psycopg.OperationalError("the connection is lost")
            return await real(self, query, *a, **kw)

        return execute

    for committed in (True, False):
        with monkeypatch.context() as m:
            m.setattr(psycopg.AsyncConnection, "execute", losing(committed))
            with pytest.raises(StateUnavailable):
                await pay(d, f"lost-{committed}")
    assert not await pay(d, "lost-True") and await pay(d, "lost-False")
    await d.close()


@run
async def test_a_call_given_up_inside_a_turn_leaves_nothing_locked_and_nothing_counted():
    d = db()
    waiting = asyncio.create_task(pay(d, "s", think=30))
    await asyncio.sleep(0.3)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert await pay(d, "s")
    await d.close()


# ------------------------------------------------------------------ what is kept, and for how long


@run
async def test_idle_sessions_are_forgotten_by_the_clock_of_the_database():
    mine, other = db(idle=60), db("somebody-else", idle=60)
    for d in (mine, other):
        assert await pay(d, "old") and await pay(d, "new")
    old = mine._key("cred", "old")
    sql("UPDATE agentrel_gateway_sessions SET at = at - interval '61 seconds' WHERE key = %s", old)
    assert await pay(mine, "old") and not await pay(mine, "new")  # idle counts from here, swept or not
    sql("UPDATE agentrel_gateway_sessions SET at = at - interval '61 seconds' WHERE key = %s", old)
    await mine.sweep()  # and takes nothing of another agent, whose sessions may live longer
    left = sql("SELECT agent, key = %s FROM agentrel_gateway_sessions ORDER BY 1, 2", old)
    assert left == [("pay", False), ("somebody-else", False), ("somebody-else", True)]
    for d in (mine, other):
        await d.close()


@run
async def test_a_session_that_cannot_be_read_is_one_whose_past_is_not_known():
    d = db()
    await pay(d, "s")
    sql("UPDATE agentrel_gateway_sessions SET body = '{\"calls\": 1}'")
    async with d.turn("cred", "s") as turn:
        assert turn.past.known is False
        await turn.save(turn.past)
    assert sql("SELECT body FROM agentrel_gateway_sessions") == [('{"calls": 1}',)]  # stays as it is
    await d.close()


@run
async def test_what_was_allowed_is_on_the_disk_whatever_the_database_does_by_default():
    d = db()
    sql(f'ALTER DATABASE "{URL.rsplit("/", 1)[1]}" SET synchronous_commit = off')  # as the suite does
    async with d._connection() as c:
        assert await (await c.execute("SHOW synchronous_commit")).fetchone() == ("on",)
    await d.close()


@run
async def test_a_proof_used_at_one_gateway_is_used_at_the_other(tmp_path):
    a, b = (ProofChecker(KeyProof(url=dpop.URL), ["ES256"], tmp_path / n, db()) for n in "ab")
    token, path = dpop.bound(), "/tools/get_session"
    once = dpop.proof(token)
    await a.check(once, token, dpop.jkt(), path)
    with pytest.raises(BadProof, match="used before"):
        await b.check(once, token, dpop.jkt(), path)
    sql("UPDATE agentrel_gateway_proofs SET ends = now() - interval '1 second'")
    await a.db.sweep()
    assert sql("SELECT * FROM agentrel_gateway_proofs") == []
    b.db.url = "postgresql://nobody:nothing@127.0.0.1:9/none"
    await b.db.close()
    with pytest.raises(BadProof, match="cannot be recorded"):
        await b.check(dpop.proof(token), token, dpop.jkt(), path)
    await a.db.close()


def test_sessions_are_shared_in_one_place_and_with_one_key(env, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CS_USER_KEY", "a-key-for-both-gateways")
    with pytest.raises(ConfigError, match="user_key"):
        make(env, shared_db="env:X")
    with pytest.raises(ConfigError, match="not both"):
        make(env, shared_db="env:X", shared_dir=str(tmp_path / "s"), user_key="env:CS_USER_KEY")
    with pytest.raises(ConfigError, match="X is not set"):
        make(env, shared_db="env:X", user_key="env:CS_USER_KEY")


@run
async def test_what_one_agent_saw_at_one_gateway_counts_for_another_agent_at_the_other(pair, monkeypatch):
    monkeypatch.setenv("MAILER_KEY", "mailer-key")
    first = {"credential_id": "cs-agent", "token": "env:CS_GATEWAY_AGENT_KEY", "actor": "a"}
    a, b = pair(agents=[first, {"credential_id": "mailer", "token": "env:MAILER_KEY", "actor": "b"}])
    mailer = {"authorization": "Bearer mailer-key"}
    mail = {"to": "a@example.test", "subject": "s", "body": "b"}
    for sid in ("db-team", "db-alone"):
        await reset(sid)
        await call(b, sid, "verify_customer", VERIFY, **mailer)
    await call(a, "db-team", "verify_customer", VERIFY)
    assert (await call(a, "db-team", "lookup_order", {"order_id": "ORD-100"})).status == 200
    assert error(await call(b, "db-team", "send_email", mail, **mailer))["rule"] == "session_risk"
    assert "lookup_order by cs-agent" in receipts(b)[-1].payload["reason"]
    assert (await call(b, "db-alone", "send_email", mail, **mailer)).status == 200


@run
async def test_only_live_sessions_of_the_named_agents_are_read():
    d = db(idle=1)
    try:
        for cred in ("a", "b", "c"):
            async with d.turn(cred, "s") as turn:
                await turn.save(Past(SessionState(taint={"reads_private": cred})))
        found = await d.others(["a", "b", "nobody"], "s")
        assert {c: p.guard.taint["reads_private"] for c, p in found.items()} == {"a": "a", "b": "b"}
        sql("UPDATE agentrel_gateway_sessions SET at = at - interval '2 seconds'")
        assert await d.others(["a", "b"], "s") == {}
    finally:
        await d.close()


@run
async def test_a_call_does_not_go_out_while_nobody_can_read_what_the_others_saw():
    d = db(url=f"postgresql://nobody@{HOST}:1/none")
    with pytest.raises(StateUnavailable):
        await d.others(["a"], "s")


# ------------------------------------------------------------------ totals over all sessions (ADR-0059)

MAILS = {**POLICY, "totals": {"paid": {"max": 25, "per": "day", "of": {"pay": "calls"}}}}
KEY = {"k" * 64: "day"}


def _counter(start, results, i: int) -> None:
    async def go() -> None:
        d = SharedDb(URL, "pay", load_policy(MAILS), 3600)
        await d.place()
        start.wait()

        async def one(n: int) -> None:
            async with d.turn("cred", f"s-{i}-{n}") as turn:  # a session of its own: nothing else is shared
                now, held = await turn.totals(KEY)
                ledger = held["k" * 64]
                if ledger.used(now) < 25:
                    ledger.add(now, Decimal(1))
                    await turn.keep_totals(held)
                    results.put(n)

        await asyncio.gather(*(one(n) for n in range(40)))
        await d.close()

    asyncio.run(go())


def test_four_processes_with_sessions_of_their_own_have_one_total():
    start, results = fork.Barrier(4, timeout=WAIT_S), fork.Queue()
    ps = [fork.Process(target=_counter, args=(start, results, i)) for i in range(4)]
    for p in ps:
        p.start()
    got = [results.get(timeout=30) for _ in range(25)]
    for p in ps:
        p.join(30)
    assert all(p.exitcode == 0 for p in ps) and results.empty() and len(got) == 25


@run
async def test_the_office_has_one_total_at_two_gateways_and_a_restart_changes_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("CS_SHARED_DB", URL)
    monkeypatch.setenv("CS_USER_KEY", "a-key-for-both-gateways")
    own = {"shared_db": "env:CS_SHARED_DB", "user_key": "env:CS_USER_KEY"}
    a, one = office(tmp_path / "a", monkeypatch, **own)
    b, two = office(tmp_path / "b", monkeypatch, **own)
    calls = (ask(gw, f"s-{gw is a}-{i}", "send_mail", to="p@a.test") for i in range(20) for gw in (a, b))
    said = await asyncio.gather(*calls)
    assert said.count("ok") == 10 == one.count("send_mail") + two.count("send_mail")
    # given back at one gateway, room for the other
    one.fails = lambda *_: httpx.Response(422)
    for _ in range(3):
        assert await ask(a, "s-x", "delete_folder", files=5) == "422"
    assert await ask(b, "s-y", "delete_folder", files=5) == "ok"
    for gw in (a, b):
        for person in ("ann", "bob"):
            await ask(gw, f"s-{person}", "whoami", person=person)
    assert await ask(a, "s-ann", "export_contacts", rows=70) == "422"
    one.fails = lambda *_: None
    assert await ask(a, "s-ann", "export_contacts", rows=70) == "ok"
    assert await ask(b, "s-ann", "export_contacts", rows=70) == "total:exports"
    assert await ask(b, "s-bob", "export_contacts", rows=70) == "ok"
    assert [t["used"] for t in await a._totals_now()] == ["10", "5", "0", None]
    text = str(sql("SELECT * FROM agentrel_gateway_totals"))
    assert not any(x in text for x in ("ann", "bob", "exports", "p@a.test"))
    await a.store.close()
    c, _ = office(tmp_path / "a", monkeypatch, **own)
    assert await ask(c, "s-new", "send_mail", to="p@a.test") == "total:mails"


@run
async def test_a_total_in_the_database_that_cannot_be_read_or_reached_refuses(tmp_path, monkeypatch):
    monkeypatch.setenv("CS_SHARED_DB", URL)
    monkeypatch.setenv("CS_USER_KEY", "a-key-for-both-gateways")
    gw, shop = office(tmp_path, monkeypatch, shared_db="env:CS_SHARED_DB", user_key="env:CS_USER_KEY")
    assert await ask(gw, "s-1", "send_mail", to="p@a.test") == "ok"
    sql("UPDATE agentrel_gateway_totals SET body = '{}'")
    assert await ask(gw, "s-2", "send_mail", to="p@a.test") == "total:mails"
    assert "cannot be read" in last_receipt(gw)["reason"]
    assert (await gw._totals_now())[0]["used"] is None
    sql("DROP TABLE agentrel_gateway_totals")  # what it cannot ask, it does not guess
    assert await ask(gw, "s-3", "send_mail", to="p@a.test") != "ok"
    assert shop.count("send_mail") == 1


@run
async def test_old_totals_leave_the_database(tmp_path, monkeypatch):
    monkeypatch.setenv("CS_SHARED_DB", URL)
    monkeypatch.setenv("CS_USER_KEY", "a-key-for-both-gateways")
    gw, _ = office(tmp_path, monkeypatch, shared_db="env:CS_SHARED_DB", user_key="env:CS_USER_KEY")
    await ask(gw, "s-1", "send_mail", to="p@a.test")
    await gw.store.sweep()
    assert len(sql("SELECT 1 FROM agentrel_gateway_totals")) == 1
    sql("UPDATE agentrel_gateway_totals SET at = at - interval '15 days'")
    await gw.store.sweep()
    assert sql("SELECT 1 FROM agentrel_gateway_totals") == []


@run
async def test_two_totals_taken_in_any_order_do_not_wait_for_each_other_forever():
    d = SharedDb(URL, "pay", load_policy(MAILS), 3600)
    keys = ["a" * 64, "b" * 64]

    async def one(n: int) -> None:
        async with d.turn("cred", f"s-{n}") as turn:
            order = keys if n % 2 else keys[::-1]
            now, held = await turn.totals(dict.fromkeys(order, "day"))
            for ledger in held.values():
                ledger.add(now, Decimal(1))
            await turn.keep_totals(held)

    await asyncio.wait_for(asyncio.gather(*(one(n) for n in range(60))), 20)
    assert set((await d.sums(dict.fromkeys(keys, "day"))).values()) == {Decimal(60)}
    await d.close()
