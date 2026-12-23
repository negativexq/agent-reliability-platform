"""ADR-0034: what a session did is not forgotten when the gateway stops. Where nothing known would mean
nothing happened, a restart must not hand the session a clean start."""

import json
import os
import stat
from pathlib import Path

import pytest
import yaml
from agentrel_gateway.config import ConfigError
from agentrel_gateway.remembered import Past, Remembered
from agentrel_gateway.spool import SpoolError
from agentrel_guardrails import SessionState, load_policy

from tests.unit.test_gateway import (  # noqa: F401 - env is a fixture
    AUTH,
    call,
    env,
    make,
    receipts,
    reset,
    run,
    verify_and_refund,
)
from tests.unit.test_gateway_subject import policy, refused, subject_config, token

WHO = {"customer_id": "C-1001", "code": "4321"}
ORDER = {"order_id": "ORD-100"}
MAIL = {"to": "a@example.test", "subject": "s", "body": "b"}


def files(env) -> list[Path]:  # noqa: F811
    return sorted((env["dir"] / "spool" / "sessions").iterdir())


@run
async def test_a_restart_does_not_clear_what_the_session_has_seen(env):  # noqa: F811
    gw, _ = make(env)
    await reset("rem-risk")
    await call(gw, "rem-risk", "verify_customer", WHO)
    await call(gw, "rem-risk", "lookup_order", ORDER)
    for _ in range(2):  # and not on the second restart either
        gw, backend = make(env)
        assert await refused(gw, "rem-risk", "verify_customer", WHO) is None
        assert await refused(gw, "rem-risk", "send_email", MAIL) == "session_risk"
        assert receipts(gw)[-1].payload["session_taint"] == ["reads_private", "untrusted_input"]
        assert not [r for r in backend.requests if r.url.path == "/tools/emails"]


@run
async def test_a_restart_does_not_give_the_session_its_calls_back(env):  # noqa: F811
    gw, _ = make(env)
    await reset("rem-rate")
    assert (await verify_and_refund(gw, "rem-rate")).status == 200
    gw, _ = make(env)
    for tool, args in (("verify_customer", WHO), ("lookup_order", ORDER), ("get_refund_policy", {})):
        assert await refused(gw, "rem-rate", tool, args) is None
    refund = {"order_id": "ORD-100", "amount": 100.0, "currency": "TRY"}
    # one refund per session: another key is another refund, the same key the same one again
    assert (
        await refused(gw, "rem-rate", "execute_refund", {**refund, "idempotency_key": "idem-0002"})
        == "rate_limit"
    )
    changed = {**refund, "amount": 5.0, "idempotency_key": "idem-0001"}
    assert await refused(gw, "rem-rate", "execute_refund", changed) == "idempotency"
    assert await refused(gw, "rem-rate", "execute_refund", {**refund, "idempotency_key": "idem-0001"}) is None


@run
async def test_a_call_cut_short_by_the_stop_counts(env):  # noqa: F811
    """The upstream may have done it: what the call used up is on disk before it goes out."""
    gw, _ = make(env)
    await reset("rem-cut")
    for tool, args in (("verify_customer", WHO), ("lookup_order", ORDER), ("get_refund_policy", {})):
        await call(gw, "rem-cut", tool, args)

    async def killed(*_, **__):
        raise SystemExit("killed")

    gw._call_route = killed
    refund = {"order_id": "ORD-100", "amount": 100.0, "currency": "TRY"}
    with pytest.raises(SystemExit):
        await call(gw, "rem-cut", "execute_refund", {**refund, "idempotency_key": "idem-0001"})
    gw, _ = make(env)
    for tool, args in (("verify_customer", WHO), ("lookup_order", ORDER), ("get_refund_policy", {})):
        await call(gw, "rem-cut", tool, args)
    assert (
        await refused(gw, "rem-cut", "execute_refund", {**refund, "idempotency_key": "idem-0002"})
        == "rate_limit"
    )


@run
async def test_the_session_keeps_its_user_over_a_restart(env):  # noqa: F811
    a, b = {"X-Subject-Token": token("ayse")}, {"X-Subject-Token": token("bora")}
    gw, _ = make(env, **subject_config(env))
    await reset("rem-user")
    assert await refused(gw, "rem-user", "get_session", **a) is None
    gw, _ = make(env, **subject_config(env))
    assert await refused(gw, "rem-user", "get_session", **b) == "subject_changed"
    assert await refused(gw, "rem-user", "get_session", **a) is None
    assert "ayse" not in "".join(p.read_text() for p in files(env))
    other = "https://other.example.test"  # its ayse is somebody else
    gw, _ = make(env, **subject_config(env, issuer=other))
    c = {"X-Subject-Token": token("ayse", iss=other)}
    assert await refused(gw, "rem-user", "get_session", **c) == "subject_changed"


BROKEN = {
    "cut short": lambda text: text[: len(text) // 2],
    "empty": lambda text: "",
    "not an object": lambda text: "[]",
    "a part is missing": lambda text: json.dumps({k: v for k, v in json.loads(text).items() if k != "taint"}),
    "another shape": lambda text: json.dumps({**json.loads(text), "calls": {"send_email": 3}}),
    "a time that is no number": lambda text: json.dumps({**json.loads(text), "calls": {"send_email": ["x"]}}),
}


@pytest.mark.parametrize("damage", BROKEN)
def test_a_past_that_cannot_be_read_is_not_an_empty_one(env, damage):  # noqa: F811
    @run
    async def body():
        gw, _ = make(env, **subject_config(env))
        await reset("rem-bad")
        assert await refused(gw, "rem-bad", "verify_customer", WHO) is None
        (file,) = files(env)
        file.write_text(BROKEN[damage](file.read_text()))
        kept = file.read_bytes()
        for _ in range(2):
            gw, _ = make(env, **subject_config(env), **policy(env, send_email={"authentication": "none"}))
            assert await refused(gw, "rem-bad", "get_session") is None  # what no rule limits goes on
            assert await refused(gw, "rem-bad", "verify_customer", WHO) == "session_state"
            assert await refused(gw, "rem-bad", "send_email", MAIL) == "session_state"
            assert receipts(gw)[-1].payload["session_taint"] == ["reads_private", "untrusted_input"]
            who = {"X-Subject-Token": token("ayse")}
            assert await refused(gw, "rem-bad", "get_session", **who) == "subject_changed"
        assert file.read_bytes() == kept
        assert await refused(gw, "rem-other", "verify_customer", WHO) != "session_state"

    body()


@run
async def test_only_what_is_needed_is_on_disk(env):  # noqa: F811
    gw, _ = make(env)
    await reset("rem-disk")
    await call(gw, "rem-disk", "get_refund_policy")
    assert files(env) == []  # nothing to remember
    await verify_and_refund(gw, "rem-disk")
    (file,) = files(env)
    text = file.read_text()
    for private in ("C-1001", "4321", "ORD-100", "rem-disk", "cs-agent", "100.0"):
        assert private not in text + file.name
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    assert stat.S_IMODE(file.parent.stat().st_mode) == 0o700
    assert "lookup_order" not in json.loads(text)["calls"]  # no limit on it


@run
async def test_an_idle_session_is_forgotten_on_disk_too(env):  # noqa: F811
    gw, _ = make(env)
    await reset("rem-idle")
    await call(gw, "rem-idle", "verify_customer", WHO)
    now = gw.clock()
    gw.clock = lambda: now + gw.config.session_idle_s + 1
    await call(gw, "rem-new", "get_refund_policy")
    assert files(env) == []


@run
async def test_a_refused_call_keeps_the_session_too(env):  # noqa: F811
    gw, _ = make(env)
    await reset("rem-used")
    await call(gw, "rem-used", "verify_customer", WHO)
    (file,) = files(env)
    os.utime(file, (1, 1))
    assert await refused(gw, "rem-used", "no_such_tool")
    gw, _ = make(env)
    assert files(env) == [file]


@run
async def test_what_cannot_be_kept_does_not_go_out(env, monkeypatch):  # noqa: F811
    gw, backend = make(env)
    await reset("rem-full")

    def full(*_):
        raise SpoolError("no space left")

    monkeypatch.setattr(gw.remembered, "save", full)
    before = len(backend.requests)
    assert (await call(gw, "rem-full", "verify_customer", WHO)).status == 503
    assert len(backend.requests) == before and gw.health()["status"] == "stopped"


def test_an_idempotency_key_that_is_secret_is_refused_at_the_start(env):  # noqa: F811
    from tests.unit.test_gateway import tools

    with pytest.raises(ConfigError, match="idempotency key"):
        make(env, tools=tools(execute_refund={"secret_args": ["idempotency_key"], "reconcile": None}))


# ----------------------------------------------------------------------------------- the files

POLICY = load_policy(
    {
        "id": "p",
        "tools": {
            "minute": {"rate_limit": {"max": 2, "per": "minute"}},
            "session": {"rate_limit": {"max": 2, "per": "session"}},
            "free": {},
        },
    }
)


class Clock:
    now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def kept(tmp_path):
    clock = Clock()
    return lambda: Remembered(tmp_path, POLICY, 3600, clock), clock, tmp_path / "sessions"


def test_calls_outside_the_minute_are_dropped_and_those_of_the_session_are_not(kept):
    new, clock, _ = kept
    old = [clock.now - 90, clock.now - 30]
    guard = SessionState(calls={"minute": list(old), "session": list(old), "free": list(old)})
    new().save("c", "s", Past(guard))
    assert new().load("c", "s").guard.calls == {"minute": old[1:], "session": old}


def test_a_file_is_one_credentials_session(kept):
    new, _, _ = kept
    r = new()
    r.save("a", "b", Past(SessionState(taint={"reads_private": "x"}), "u"))
    assert new().load("a", "b") == Past(SessionState(taint={"reads_private": "x"}), "u")
    for other in (("b", "a"), ("a", "c"), ("z", "b"), ("ab", ""), ("", "ab")):
        assert new().load(*other) == Past()
    r.forget("a", "b")
    assert new().load("a", "b") == Past()
    r.forget("a", "b")  # once more is no error


def test_an_id_the_agent_picks_is_no_path(kept):
    new, _, directory = kept
    new().save("a", "../../evil\0x" * 50, Past(SessionState(taint={"reads_private": "x"})))
    (file,) = directory.iterdir()
    assert file.parent == directory and len(file.name) == 69


def test_an_idle_file_is_gone_and_a_used_one_is_not(kept):
    new, clock, directory = kept
    r = new()
    for sid in ("idle", "used"):
        r.save("c", sid, Past(SessionState(taint={"reads_private": "x"})))
    clock.now += 3000
    r.used("c", "used")  # a refused call writes nothing and still uses the session
    clock.now += 1000
    assert r.load("c", "idle") == Past() and r.load("c", "used").guard.taint
    assert len(list(directory.iterdir())) == 1  # or a call that writes nothing would bring it back
    r.save("c", "idle", Past(SessionState(taint={"reads_private": "x"})))
    clock.now += 3000
    (directory / "x.tmp").write_text("{")
    new()  # a start clears what is idle, and what a stop left half written
    assert len(list(directory.iterdir())) == 1


def test_a_failed_write_is_told(kept):
    new, _, directory = kept
    r = new()
    os.chmod(directory, 0o500)
    try:
        with pytest.raises(SpoolError):
            r.save("c", "s", Past(SessionState(taint={"reads_private": "x"})))
    finally:
        os.chmod(directory, 0o700)


def test_the_policy_of_the_demo_is_one_that_needs_this(env):  # noqa: F811
    p = yaml.safe_load(Path(policy(env)["policy"]).read_text())
    assert p["session_risk"] and [t for t in p["tools"].values() if t.get("rate_limit")]
