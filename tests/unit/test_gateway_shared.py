"""ADR-0041: several gateways of one agent that share what a session did. The race is between real processes,
since a lock that only one process can see would pass any test inside it."""

import asyncio
import json
import multiprocessing
import os
import time
from contextlib import nullcontext
from decimal import Decimal

import pytest
from agentrel_gateway import remembered as rem
from agentrel_gateway.config import ConfigError, KeyProof
from agentrel_gateway.proof import BadProof, ProofChecker
from agentrel_gateway.remembered import Past, Remembered, SessionBusy
from agentrel_gateway.spool import Spool, SpoolError
from agentrel_guardrails import SessionState, load_policy
from agentrel_guardrails import receipts as rc

import tests.unit.test_gateway_proof as dpop
from tests.support.waits import WAIT_S
from tests.unit.test_gateway import call, receipts, reset, run
from tests.unit.test_gateway_mcp import env, helpdesk, make  # noqa: F401 - fixtures

fork = multiprocessing.get_context("spawn")
VERIFY = {"customer_id": "C-1001", "code": "4321"}
REFUND = {"order_id": "ORD-100", "amount": 100.0, "currency": "TRY", "idempotency_key": "idem-0001"}
POLICY = {"id": "p", "tools": {"pay": {"authentication": "none", "rate_limit": {"max": 1, "per": "session"}}}}


@pytest.fixture
def pair(env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CS_USER_KEY", "a-key-for-both-gateways")

    def go(n: int = 2, **kw):
        out = []
        for i in range(n):
            own = {"spool_dir": str(env["dir"] / f"spool-{i}"), "shared_dir": str(env["dir"] / "shared")}
            out.append(make(env, **{**own, "user_key": "env:CS_USER_KEY", **kw})[0])
        return out

    return go


@run
async def test_what_a_session_did_at_one_gateway_counts_at_the_other(pair):
    a, b = pair()
    await reset("sh-1", "legacy")
    for gw in (a, b):  # who the customer is, each learns from an answer it saw itself
        assert (await call(gw, "sh-1", "verify_customer", VERIFY)).status == 200
    assert (await call(a, "sh-1", "execute_refund", REFUND)).status == 200
    second = await call(b, "sh-1", "execute_refund", {**REFUND, "idempotency_key": "idem-0002"})
    assert second.status == 403 and json.loads(second.body)["error"]["rule"] == "rate_limit"
    # and back: the third code tried in this session is the last, wherever the others were tried
    assert (await call(a, "sh-1", "verify_customer", VERIFY)).status == 200
    assert (await call(b, "sh-1", "verify_customer", VERIFY)).status == 403
    # each signs a chain of its own
    assert [r.payload["tool"] for r in receipts(b)] == [
        "verify_customer",
        "execute_refund",
        "verify_customer",
    ]


@run
async def test_a_customer_known_at_one_gateway_is_unknown_at_the_other(pair):
    """Facts about a person are not written to the shared folder; not knowing them refuses."""
    a, b = pair()
    await reset("sh-2", "legacy")
    await call(a, "sh-2", "verify_customer", VERIFY)
    assert (await call(b, "sh-2", "execute_refund", REFUND)).status == 403
    text = "".join(p.read_text() for p in (a.remembered.dir).iterdir())
    assert "C-1001" not in text and "4321" not in text


@run
async def test_without_a_shared_folder_each_counts_alone(env):  # noqa: F811
    a, _ = make(env, spool_dir=str(env["dir"] / "one"))
    b, _ = make(env, spool_dir=str(env["dir"] / "two"))
    await reset("sh-3", "legacy")
    for gw in (a, b):
        for _ in range(3):
            assert (await call(gw, "sh-3", "verify_customer", VERIFY)).status == 200


def test_a_shared_folder_needs_its_own_place_and_one_key_for_users(env, monkeypatch):  # noqa: F811
    with pytest.raises(ConfigError, match="user_key"):
        make(env, shared_dir=str(env["dir"] / "shared"))
    monkeypatch.setenv("CS_USER_KEY", "a-key-for-both-gateways")
    with pytest.raises(ConfigError, match="give two folders"):
        make(
            env, shared_dir=str(env["dir"] / "s"), spool_dir=str(env["dir"] / "s"), user_key="env:CS_USER_KEY"
        )
    monkeypatch.setenv("CS_USER_KEY", "short")
    with pytest.raises(ConfigError, match="user_key is shorter"):
        make(env, user_key="env:CS_USER_KEY")


def test_the_same_user_is_the_same_hash_at_both(pair):
    a, b = pair()
    assert a._user_key == b._user_key


# ------------------------------------------------------------------ real processes


def _pay(folder: str, sid: str, start, results, locked: bool) -> None:
    policy = load_policy(POLICY)
    r = Remembered(folder, policy, 3600, shared=True)
    if not locked:
        r.held = lambda *a: nullcontext()  # type: ignore[method-assign]
    start.wait()
    for n in range(40):
        with r.held("cred", f"{sid}-{n}"):
            past = r.load("cred", f"{sid}-{n}")
            if not past.guard.calls.get("pay"):
                time.sleep(0.0005)
                past.guard.calls["pay"] = [time.time()]
                r.save("cred", f"{sid}-{n}", past)
                results.put(n)


def _race(tmp_path, locked: bool) -> list[int]:
    start, results = fork.Barrier(4, timeout=WAIT_S), fork.Queue()
    ps = [fork.Process(target=_pay, args=(str(tmp_path), "s", start, results, locked)) for _ in range(4)]
    for p in ps:
        p.start()
    got = []
    while any(p.is_alive() for p in ps) or not results.empty():
        while not results.empty():
            got.append(results.get())
        time.sleep(0.01)
    assert all(p.exitcode == 0 for p in ps)
    return got


def _count(folder: str, start, results, locked: bool, i: int) -> None:
    async def go() -> None:
        r = Remembered(folder, load_policy(POLICY), 3600, shared=True)
        if not locked:
            r.locked = lambda *a: nullcontext()  # type: ignore[method-assign]
        start.wait()
        for n in range(60):
            async with r.turn("cred", f"s-{i}-{n}") as turn:  # each in a session of its own
                now, held = await turn.totals({"total": "day"})
                time.sleep(0.0005)
                held["total"].add(now, Decimal(1))
                await turn.keep_totals(held)
        results.put(i)

    asyncio.run(go())


def _counted_by_four(tmp_path, locked: bool) -> Decimal:
    start, results = fork.Barrier(4, timeout=WAIT_S), fork.Queue()
    ps = [fork.Process(target=_count, args=(str(tmp_path), start, results, locked, i)) for i in range(4)]
    for p in ps:
        p.start()
    for p in ps:
        p.join(60)
    assert all(p.exitcode == 0 for p in ps)
    return (
        Remembered(str(tmp_path), load_policy(POLICY), 3600, shared=True)
        .ledger("total", "day")
        .used(time.time())
    )


def test_four_processes_add_to_one_total_and_none_is_lost(tmp_path):
    assert _counted_by_four(tmp_path / "with", True) == 240
    assert _counted_by_four(tmp_path / "without", False) < 240  # the test would see it


def test_of_four_processes_one_makes_the_only_call_a_session_has(tmp_path):
    assert sorted(_race(tmp_path / "with", True)) == list(range(40))
    # the same without the lock: the test would see it
    assert len(_race(tmp_path / "without", False)) > 40


def _hold(folder: str, held, done) -> None:
    r = Remembered(folder, load_policy(POLICY), 3600, shared=True)
    with r.held("cred", "s"):
        held.set()
        done.wait(20)


def test_a_gateway_that_does_not_let_go_does_not_stop_the_other(tmp_path, monkeypatch):
    monkeypatch.setattr(rem, "LOCK_WAIT_S", 0.1)
    held, done = fork.Event(), fork.Event()
    p = fork.Process(target=_hold, args=(str(tmp_path), held, done))
    p.start()
    assert held.wait(20)
    r = Remembered(tmp_path, load_policy(POLICY), 3600, shared=True)
    with pytest.raises(SessionBusy), r.held("cred", "s"):
        pass
    p.kill()  # the lock goes with the process
    p.join()
    with r.held("cred", "s"):
        pass


@run
async def test_a_busy_session_is_an_answer_and_no_call(pair, monkeypatch):
    a, _ = pair()
    await reset("sh-4", "legacy")

    def busy(*_):
        raise SessionBusy("another gateway holds this session")

    monkeypatch.setattr(a.remembered, "turn", busy)
    ans = await call(a, "sh-4", "verify_customer", VERIFY)
    assert ans.status == 503 and json.loads(ans.body)["error"]["code"] == "session_busy"
    assert receipts(a) == [] and a.broken is None


def _open_spool(folder: str, held, done) -> None:
    spool = Spool(folder)
    held.set()
    done.wait(20)
    assert spool


def test_two_processes_cannot_write_one_chain(tmp_path):
    held, done = fork.Event(), fork.Event()
    p = fork.Process(target=_open_spool, args=(str(tmp_path), held, done))
    p.start()
    assert held.wait(20)
    with pytest.raises(SpoolError, match="needs its own spool_dir"):
        Spool(tmp_path)
    p.kill()
    p.join()
    Spool(tmp_path)  # a gateway that was killed does not block the next start


# ------------------------------------------------------------------ files that others use too


def test_a_file_another_gateway_still_uses_is_not_removed(tmp_path):
    now = [1000.0]
    a = Remembered(tmp_path, load_policy(POLICY), 60, clock=lambda: now[0], shared=True)
    b = Remembered(tmp_path, load_policy(POLICY), 60, clock=lambda: now[0], shared=True)
    a.save("cred", "s", Past(SessionState(calls={"pay": [1000.0]})))
    now[0] = 1050.0
    b.used("cred", "s")
    now[0] = 1070.0  # idle at a, used 20 s ago at b
    a.forget("cred", "s")
    assert b.load("cred", "s").guard.calls == {"pay": [1000.0]}
    now[0] = 1200.0
    a.forget("cred", "s")
    assert not list(a.dir.iterdir())


def test_a_start_leaves_the_file_another_gateway_is_writing(tmp_path):
    a = Remembered(tmp_path, load_policy(POLICY), 60, shared=True)
    (a.dir / "ab.7.tmp").write_text("half")
    Remembered(tmp_path, load_policy(POLICY), 60, shared=True)
    assert (a.dir / "ab.7.tmp").exists()
    os.utime(a.dir / "ab.7.tmp", (1, 1))
    Remembered(tmp_path, load_policy(POLICY), 60, shared=True)
    assert not (a.dir / "ab.7.tmp").exists()


@run
async def test_a_proof_used_at_one_gateway_is_used_at_the_other(tmp_path):
    a, b = (ProofChecker(KeyProof(url=dpop.URL), ["ES256"], tmp_path / "proofs") for _ in range(2))
    token = dpop.bound()
    once = dpop.proof(token)
    await a.check(once, token, dpop.jkt(), "/tools/get_session")
    with pytest.raises(BadProof, match="used before"):
        await b.check(once, token, dpop.jkt(), "/tools/get_session")


@run
async def test_a_checkpoint_says_which_folder_the_sessions_are_in(pair, env):  # noqa: F811
    def said(gw):
        key = {gw.config.signing.key_id: gw.chain.key.public_key()}
        last = [r for r in gw.spool.pending(100)[0] if r.kind == "checkpoint"][-1]
        return rc.open_envelope(last.envelope, key).payload

    a, b = pair()
    alone, _ = make(env, spool_dir=str(env["dir"] / "spool-alone"))
    for gw in (a, b, alone):
        await gw.checkpoint()
    assert said(a)["sessions_in"] == said(b)["sessions_in"] and len(said(a)["sessions_in"]) == 32
    assert "sessions_in" not in said(alone)  # a platform from before would refuse the field
    # another folder is another id, whatever it is called
    (c,) = pair(1, spool_dir=str(env["dir"] / "spool-c"), shared_dir=str(env["dir"] / "other"))
    await c.checkpoint()
    assert said(c)["sessions_in"] != said(a)["sessions_in"]
    # the disk went away under the gateway, or somebody wrote something else there: it no longer says so
    for left in (None, "no id"):
        (env["dir"] / "shared" / "id").unlink(missing_ok=True)
        if left:
            (env["dir"] / "shared" / "id").write_text(left)
        await a.checkpoint()
        assert "sessions_in" not in said(a)
    # the next gateway that starts there gives it a new one, and both name it
    (d,) = pair(1, spool_dir=str(env["dir"] / "spool-d"))
    for gw in (a, d):
        await gw.checkpoint()
    assert said(a)["sessions_in"] == said(d)["sessions_in"]


def _names(folder, together, out):
    token = rem.secrets.token_hex
    rem.secrets.token_hex = lambda n: (time.sleep(0.2), token(n))[1]  # between the look and the write
    together.wait()
    out.put(Remembered(folder, load_policy(json.dumps(POLICY)), 60, shared=True).folder())


def test_gateways_that_start_together_give_the_folder_one_id(tmp_path):
    together, out = fork.Barrier(6, timeout=WAIT_S), fork.Queue()
    started = [fork.Process(target=_names, args=(tmp_path, together, out)) for _ in range(6)]
    for p in started:
        p.start()
    ids = {out.get(timeout=30) for _ in started}
    for p in started:
        p.join(10)
    assert len(ids) == 1 and None not in ids
    assert [p.name for p in tmp_path.glob("id*")] == ["id"]  # nothing half written stays
