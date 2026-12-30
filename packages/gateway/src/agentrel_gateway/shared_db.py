"""What the gateways of one agent share, in PostgreSQL (ADR-0046): their sessions, the used proofs, what the
policy's totals count (ADR-0059), and which changes are under way (ADR-0068).

The folder of ADR-0041 needs a disk that every gateway can write and that locks files. This is the same state
for gateways on different machines. One transaction reads a session, holds it while the call is decided, and
writes it; the call goes out after the commit. Two calls at two gateways therefore do not both count as the
first, and what was committed outlives the gateway.

When the database does not answer, nobody can tell what the session did, so the call is refused (503) and does
not go out. The gateway goes on: the next call asks again. A commit whose answer was lost may have counted a
call that never went out, never the other way round.
"""

import asyncio
import contextlib
import hashlib
import json
import logging
import secrets
import time
from collections.abc import AsyncIterator, Callable, Iterable, Mapping
from decimal import Decimal
from typing import Any, Literal

import psycopg
from agentrel_guardrails import GuardrailPolicy
from psycopg.pq import TransactionStatus

from agentrel_gateway.changes import Change, hidden
from agentrel_gateway.remembered import (
    LOCK_WAIT_S,
    Past,
    SessionBusy,
    StateUnavailable,
    Turn,
    body,
    limits,
    nothing,
    past,
)
from agentrel_gateway.totals import KEEP_S, Ledger, read

log = logging.getLogger("agentrel_gateway")
CONNECT_S = 3
ANSWER_S = 5.0  # for one step, longer than a session is waited for
CONNECTIONS = 10
THERE_S = 2.0
SETUP = """
CREATE TABLE IF NOT EXISTS agentrel_gateway_sessions (
    agent text NOT NULL, key text NOT NULL, body text NOT NULL,
    at timestamptz NOT NULL DEFAULT clock_timestamp(), PRIMARY KEY (agent, key)
) WITH (fillfactor = 70);
CREATE TABLE IF NOT EXISTS agentrel_gateway_proofs (
    agent text NOT NULL, id text NOT NULL, ends timestamptz NOT NULL, PRIMARY KEY (agent, id)
);
CREATE TABLE IF NOT EXISTS agentrel_gateway_stores (agent text PRIMARY KEY, id text NOT NULL);
CREATE TABLE IF NOT EXISTS agentrel_gateway_totals (
    agent text NOT NULL, key text NOT NULL, body text NOT NULL,
    at timestamptz NOT NULL DEFAULT clock_timestamp(), PRIMARY KEY (agent, key)
) WITH (fillfactor = 70);
CREATE TABLE IF NOT EXISTS agentrel_gateway_changes (
    agent text NOT NULL, call text NOT NULL, place text NOT NULL, wants text NOT NULL,
    sent timestamptz NOT NULL, ends timestamptz NOT NULL, done boolean NOT NULL, PRIMARY KEY (agent, call)
);
CREATE INDEX IF NOT EXISTS agentrel_gateway_changes_place ON agentrel_gateway_changes (agent, place);
"""
# one statement: it makes the row or waits for the one who holds it, and then sees what that one wrote
TAKE = """
INSERT INTO agentrel_gateway_sessions AS s (agent, key, body) VALUES (%(agent)s, %(key)s, '')
ON CONFLICT (agent, key) DO UPDATE SET at = clock_timestamp(),
    body = CASE WHEN s.at < clock_timestamp() - make_interval(secs => %(idle)s) THEN '' ELSE s.body END
RETURNING body
"""
TAKE_TOTAL = """
INSERT INTO agentrel_gateway_totals AS t (agent, key, body) VALUES (%s, %s, '')
ON CONFLICT (agent, key) DO UPDATE SET at = clock_timestamp()
RETURNING body, extract(epoch FROM at)::float8
"""
PUT_CHANGE = """
INSERT INTO agentrel_gateway_changes (agent, call, place, wants, sent, ends, done)
VALUES (%(agent)s, %(call)s, %(place)s, %(wants)s, clock_timestamp() - make_interval(secs => %(ago)s),
    clock_timestamp() + make_interval(secs => %(left)s), {done})
ON CONFLICT (agent, call) DO UPDATE SET ends = excluded.ends, done = excluded.done
"""
OTHERS = """
SELECT done FROM agentrel_gateway_changes WHERE agent = %(agent)s AND place = %(place)s
    AND call <> %(call)s AND ends > clock_timestamp()
"""


class SharedDb:
    def __init__(
        self,
        url: str,
        agent: str,
        policy: GuardrailPolicy,
        idle_s: float,
        clock: Callable[[], float] = time.time,
        changes: bool = False,
    ):
        """`changes`: a tool has a record that says which changes are open."""
        self.url, self.agent, self.idle_s, self.clock = url, agent, idle_s, clock
        self.limited = limits(policy)
        self.needs = ["agentrel_gateway_stores"]
        self.needs += ["agentrel_gateway_totals"] if policy.totals else []
        self.needs += ["agentrel_gateway_changes"] if changes else []
        self.free: list[psycopg.AsyncConnection] = []
        self.watch: psycopg.AsyncConnection | None = None
        self.slots = asyncio.Semaphore(CONNECTIONS)
        self.store: str | None = None

    # ------------------------------------------------------------------ connections

    async def _connect(self) -> psycopg.AsyncConnection:
        c = await psycopg.AsyncConnection.connect(self.url, connect_timeout=CONNECT_S, autocommit=True)
        try:
            # a gateway that stops answering inside a turn lets go of the session after a while
            await c.execute(f"SET lock_timeout = {int(LOCK_WAIT_S * 1000)}")
            await c.execute("SET idle_in_transaction_session_timeout = 5000")
            row = await (await c.execute("SHOW synchronous_commit")).fetchone()
            if row == ("off",):  # what a call was allowed on has to be on the disk before it goes out
                await c.execute("SET synchronous_commit = on")
            self.store = await self._named(c)
        except BaseException:
            await c.close()
            raise
        return c

    async def _named(self, c: psycopg.AsyncConnection) -> str:
        """The id of what this agent's gateways share here: those that name the same one do share it."""
        absent = "SELECT t FROM unnest(%s::text[]) t WHERE to_regclass(t) IS NULL"
        missing = [t for (t,) in await (await c.execute(absent, (self.needs,))).fetchall()]
        if missing:  # an account that may not create tables finds them made
            try:
                async with c.transaction():
                    await c.execute("SELECT pg_advisory_xact_lock(hashtext('agentrel_gateway'))")
                    await c.execute(SETUP)
            except psycopg.errors.InsufficientPrivilege:
                log.error(
                    "no call is let through: %s is missing, and has to be made by hand", ", ".join(missing)
                )
                raise
        await c.execute(
            "INSERT INTO agentrel_gateway_stores (agent, id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (self.agent, secrets.token_hex(16)),
        )
        row = await (
            await c.execute("SELECT id FROM agentrel_gateway_stores WHERE agent = %s", (self.agent,))
        ).fetchone()
        assert row is not None
        return str(row[0])

    @contextlib.asynccontextmanager
    async def _connection(self) -> AsyncIterator[psycopg.AsyncConnection]:
        """One that answers: the database may have been restarted since the last call."""
        async with self.slots:
            c = None
            while self.free and c is None:
                c = self.free.pop()
                try:
                    async with asyncio.timeout(ANSWER_S):
                        await c.execute("")
                except (psycopg.Error, OSError):  # a TimeoutError is an OSError
                    await c.close()
                    c = None
            if c is None:
                async with asyncio.timeout(CONNECT_S + ANSWER_S):
                    c = await self._connect()
            try:
                yield c
            finally:
                if c.pgconn.transaction_status == TransactionStatus.IDLE:
                    self.free.append(c)
                else:
                    await c.close()

    async def close(self) -> None:
        while self.free:
            await self.free.pop().close()
        if self.watch is not None:
            await self.watch.close()

    async def there(self) -> bool:
        """Asked over a connection of its own: the others can all be waiting for a database that is away. One
        that is only a copy of the database answers too, and can write nothing."""
        for _ in range(2):  # one that was open before the database restarted says nothing about it
            old = self.watch is not None
            try:
                async with asyncio.timeout(THERE_S):
                    self.watch = self.watch or await self._connect()
                    row = await (await self.watch.execute("SELECT pg_is_in_recovery()")).fetchone()
                    return row == (False,)
            except (psycopg.Error, OSError):  # a TimeoutError is an OSError
                if self.watch is not None:
                    await self.watch.close()
                    self.watch = None
                if not old:
                    break
        return False

    # ------------------------------------------------------------------ sessions

    def _key(self, credential: str, sid: str) -> str:
        return hashlib.sha256(f"{credential}\0{sid}".encode()).hexdigest()

    @contextlib.asynccontextmanager
    async def turn(self, credential: str, sid: str) -> AsyncIterator[Turn]:
        """Held while a call of the session is decided, and committed at the end. Raises SessionBusy or
        StateUnavailable, also at the end: then the call must not go out."""
        try:
            async with self._connection() as c:
                try:
                    async with asyncio.timeout(ANSWER_S):
                        await c.execute("BEGIN")
                        key = self._key(credential, sid)
                        given = {"agent": self.agent, "key": key, "idle": self.idle_s}
                        row = await (await c.execute(TAKE, given)).fetchone()
                    assert row is not None
                    yield _DbTurn(self, c, key, past(row[0]) if row[0] else Past())
                    async with asyncio.timeout(ANSWER_S):
                        await c.execute("COMMIT")
                        if c.pgconn.transaction_status != TransactionStatus.IDLE:
                            raise psycopg.OperationalError("not committed")
                except BaseException:
                    if c.pgconn.transaction_status != TransactionStatus.IDLE:
                        await c.close()  # ends the transaction, whatever state it is in
                    raise
        except psycopg.errors.LockNotAvailable as exc:
            raise SessionBusy("another gateway holds this session") from exc
        except (psycopg.Error, OSError) as exc:
            # no detail in it: a connection error may name the user and the host
            log.error("the shared database did not answer: %s", exc)
            raise StateUnavailable("what the session did cannot be read or written right now") from exc

    async def others(self, credentials: Iterable[str], sid: str) -> dict[str, Past]:
        """Raises StateUnavailable: what cannot be read may be what the call must not go out for."""
        of = {self._key(c, sid): c for c in credentials}
        try:
            async with self._connection() as c, asyncio.timeout(ANSWER_S):
                rows = await (
                    await c.execute(
                        "SELECT key, body FROM agentrel_gateway_sessions WHERE agent = %s AND key = ANY(%s)"
                        " AND at >= clock_timestamp() - make_interval(secs => %s)",
                        (self.agent, list(of), self.idle_s),
                    )
                ).fetchall()
        except (psycopg.Error, OSError) as exc:
            log.error("the shared database did not answer: %s", exc)
            raise StateUnavailable("what other agents of this session did cannot be read right now") from exc
        return {of[key]: past(text) if text else Past() for key, text in rows}

    async def sweep(self) -> None:
        """Forgets this agent's idle sessions and the proofs that are too old to be taken."""
        try:
            async with self._connection() as c, asyncio.timeout(ANSWER_S):
                await c.execute(
                    "DELETE FROM agentrel_gateway_sessions WHERE (agent, key) IN (SELECT agent, key"
                    " FROM agentrel_gateway_sessions WHERE agent = %s"
                    " AND at < clock_timestamp() - make_interval(secs => %s) FOR UPDATE SKIP LOCKED)",
                    (self.agent, self.idle_s),
                )
                await c.execute(
                    "DELETE FROM agentrel_gateway_proofs WHERE agent = %s AND ends < clock_timestamp()",
                    (self.agent,),
                )
                if "agentrel_gateway_changes" in self.needs:
                    await c.execute(
                        "DELETE FROM agentrel_gateway_changes WHERE agent = %s AND ends < clock_timestamp()",
                        (self.agent,),
                    )
                if "agentrel_gateway_totals" in self.needs:
                    await c.execute(
                        "DELETE FROM agentrel_gateway_totals WHERE (agent, key) IN (SELECT agent, key"
                        " FROM agentrel_gateway_totals WHERE agent = %s"
                        " AND at < clock_timestamp() - make_interval(secs => %s) FOR UPDATE SKIP LOCKED)",
                        (self.agent, KEEP_S),
                    )
        except (psycopg.Error, OSError) as exc:
            log.warning("idle sessions stay in the shared database for now: %s", exc)

    async def sums(self, keys: Mapping[str, str]) -> dict[str, Decimal | None]:
        try:
            async with self._connection() as c, asyncio.timeout(ANSWER_S):
                rows = await (
                    await c.execute(
                        "SELECT key, body, extract(epoch FROM clock_timestamp())::float8"
                        " FROM agentrel_gateway_totals WHERE agent = %s AND key = ANY(%s)",
                        (self.agent, list(keys)),
                    )
                ).fetchall()
        except (psycopg.Error, OSError) as exc:
            log.error("the shared database did not answer: %s", exc)
            return dict.fromkeys(keys)
        out: dict[str, Decimal | None] = dict.fromkeys(keys, Decimal(0))
        for key, text, now in rows:
            ledger = _ledger(text, keys[key])
            out[key] = ledger.used(now) if ledger else None
        return out

    async def place(self) -> str | None:
        """Which store this is, for the checkpoint. Asked again when the database had not answered."""
        if self.store is None:
            try:
                async with self._connection():
                    pass
            except (psycopg.Error, OSError) as exc:
                log.error("the shared database did not answer: %s", exc)
        return self.store

    # ------------------------------------------------------------------ used proofs

    async def first_use(self, name: str, keep_s: float) -> bool:
        """Whether nobody has used this proof. Raises OSError when that cannot be told."""
        try:
            async with self._connection() as c, asyncio.timeout(ANSWER_S):
                done = await c.execute(
                    "INSERT INTO agentrel_gateway_proofs (agent, id, ends)"
                    " VALUES (%s, %s, clock_timestamp() + make_interval(secs => %s)) ON CONFLICT DO NOTHING",
                    (self.agent, name, keep_s),
                )
                return done.rowcount == 1
        except psycopg.Error as exc:
            log.error("the shared database did not answer: %s", exc)
            raise OSError("the shared database did not answer") from exc


class InDb:
    """The changes of `changes.Changes`. Times are told as how long ago or how long from now, so that they are
    all by the clock of the database."""

    def __init__(self, db: SharedDb, key: bytes):
        self.db, self.key = db, key

    async def _ask(self, text: str, c: Change, until: float = 0) -> tuple[Any, ...] | None:
        now = time.time()
        given = {
            "agent": self.db.agent,
            "call": c.call,
            "place": hidden(self.key, c.place),
            "wants": hidden(self.key, c.wants),
            "ago": now - c.sent_at,
            "left": until - now,
        }
        try:
            async with self.db._connection() as conn, asyncio.timeout(ANSWER_S):
                done = await conn.execute(text, given)
                return await done.fetchone() if done.description else None
        except (psycopg.Error, OSError) as exc:
            log.error("the shared database did not answer: %s", exc)
            raise StateUnavailable("which changes are open cannot be read or written right now") from exc

    async def open(self, c: Change, until: float) -> None:
        await self._ask(PUT_CHANGE.format(done="false"), c, until)

    async def contested(self, c: Change) -> bool:
        return await self._ask(f"{OTHERS} AND NOT done AND wants <> %(wants)s LIMIT 1", c) is not None

    async def close(self, c: Change) -> None:
        await self._ask("DELETE FROM agentrel_gateway_changes WHERE agent = %(agent)s AND call = %(call)s", c)

    async def done(self, c: Change, until: float) -> None:
        await self._ask(PUT_CHANGE.format(done="true"), c, until)

    async def later(self, c: Change) -> Literal["open", "done"] | None:
        after = "AND sent > clock_timestamp() - make_interval(secs => %(ago)s) ORDER BY done DESC LIMIT 1"
        row = await self._ask(f"{OTHERS} {after}", c)
        return None if row is None else "done" if row[0] else "open"

    async def sweep(self) -> None:
        pass  # with the sessions


class _DbTurn:
    def __init__(self, db: SharedDb, c: psycopg.AsyncConnection, key: str, found: Past):
        self.db, self.c, self.key = db, c, key
        self.past: Past | None = found
        self.empty = found.known and nothing(body(found, db.limited, db.clock()))

    async def save(self, p: Past) -> None:
        doc = body(p, self.db.limited, self.db.clock())
        if not p.known or (self.empty and nothing(doc)):
            return
        async with asyncio.timeout(ANSWER_S):
            await self.c.execute(
                "UPDATE agentrel_gateway_sessions SET body = %s WHERE agent = %s AND key = %s",
                (json.dumps(doc), self.db.agent, self.key),
            )

    async def totals(self, keys: Mapping[str, str]) -> tuple[float, dict[str, Ledger | None]]:
        now, found = 0.0, {}
        async with asyncio.timeout(ANSWER_S):
            for key in sorted(keys):  # in one order, or two calls could wait for each other
                row = await (await self.c.execute(TAKE_TOTAL, (self.db.agent, key))).fetchone()
                assert row is not None
                found[key], now = _ledger(row[0], keys[key]), max(now, row[1])
        return now, found

    async def keep_totals(self, ledgers: Mapping[str, Ledger]) -> None:
        async with asyncio.timeout(ANSWER_S):
            for key, ledger in ledgers.items():
                await self.c.execute(
                    "UPDATE agentrel_gateway_totals SET body = %s WHERE agent = %s AND key = %s",
                    (json.dumps(ledger.body()), self.db.agent, key),
                )


def _ledger(text: str, per: str) -> Ledger | None:
    if not text:
        return Ledger(per)
    try:
        return read(per, json.loads(text))
    except ValueError as exc:
        log.error("a total cannot be read, what counts in it is refused: %s", exc)
        return None
