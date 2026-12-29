"""ADR-0034: agents with a credential each that work on one conversation. What one has seen counts for the
others under the same session id, or an agent gets around `session_risk` by asking a second one to send."""

import json
import logging
import os

import pytest
import yaml
from agentrel_gateway.remembered import Past, Remembered
from agentrel_guardrails import SessionState, load_policy

from tests.unit.test_gateway import AUTH, call, env, make, receipts, reset, run  # noqa: F401 - env is a fixture
from tests.unit.test_gateway_subject import ACTOR, policy, refused, subject_config, token

MAILER, READER = "agent://mailer", "agent://reader"
AS = {"mailer": {"authorization": "Bearer mailer-key"}, "reader": {"authorization": "Bearer reader-key"}}
WHO = {"customer_id": "C-1001", "code": "4321"}
ORDER = {"order_id": "ORD-100"}
MAIL = {"to": "a@example.test", "subject": "s", "body": "b"}
BOTH = ["reads_private", "untrusted_input"]


@pytest.fixture
def team(env, monkeypatch):  # noqa: F811
    """A gateway for three agents. The mailer may send without a customer who is signed in."""
    monkeypatch.setenv("MAILER_KEY", "mailer-key")
    monkeypatch.setenv("READER_KEY", "reader-key")
    agents = [
        {"credential_id": "cs-agent", "token": "env:CS_GATEWAY_AGENT_KEY", "actor": ACTOR},
        {"credential_id": "mailer", "token": "env:MAILER_KEY", "actor": MAILER},
        {"credential_id": "reader", "token": "env:READER_KEY", "actor": READER},
    ]

    def go(tools=None, **over):
        rules = {"send_email": {"authentication": "none"}, **(tools or {})}
        return make(env, **{**subject_config(env), **policy(env, **rules), "agents": agents, **over})

    return go


async def send(gw, sid, who="mailer", **headers):
    return await refused(gw, sid, "send_email", MAIL, **{**(AS.get(who) or AUTH), **headers})


async def look(gw, sid):
    assert await refused(gw, sid, "verify_customer", WHO) is None
    assert await refused(gw, sid, "lookup_order", ORDER) is None


@run
async def test_a_second_agent_does_not_send_what_the_first_one_read(team):
    gw, backend = team()
    await reset("team-1")
    assert await send(gw, "team-1") is None  # nothing was read yet
    await look(gw, "team-1")
    assert await send(gw, "team-1") == "session_risk"
    last = receipts(gw)[-1].payload
    assert last["session_taint"] == BOTH and last["act"]["credential_id"] == "mailer"
    assert "by cs-agent" in last["reason"]
    assert len([r for r in backend.requests if r.url.path == "/tools/emails"]) == 1


@run
async def test_what_the_second_agent_read_counts_for_the_one_that_asked_it(team):
    """Its answer goes back, so the first one may have it."""
    gw, _ = team()
    await reset("team-2")
    await look(gw, "team-2")
    for who in ("reader", "mailer", "cs-agent"):
        assert await send(gw, "team-2", who) == "session_risk"
    assert " by " not in receipts(gw)[-1].payload["reason"]  # it read that itself


@run
async def test_one_half_each_makes_the_whole(team):
    """One agent has the private data, the other one read the stranger's text."""
    rules = {"get_session": {"labels": ["untrusted_input"]}, "verify_customer": {"labels": ["reads_private"]}}
    gw, _ = team(rules)
    await reset("team-3")
    assert await refused(gw, "team-3", "verify_customer", WHO) is None
    assert await send(gw, "team-3") is None
    assert await refused(gw, "team-3", "get_session", **AS["reader"]) is None
    for who in ("cs-agent", "reader", "mailer"):
        assert await send(gw, "team-3", who) == "session_risk"
        if who == "cs-agent":  # it verified the customer itself
            assert "private data (verify_customer) and" in receipts(gw)[-1].payload["reason"]
    assert "get_session by reader" in receipts(gw)[-1].payload["reason"]


@run
async def test_another_conversation_is_not_touched(team):
    gw, _ = team()
    for sid in ("team-4", "team-5"):
        await reset(sid)
    await look(gw, "team-4")
    assert await send(gw, "team-5") is None


@run
async def test_it_holds_over_a_restart_and_when_the_first_session_is_forgotten(team, env):  # noqa: F811
    open_to_all = {"get_refund_policy": {"authentication": "none"}}
    gw, _ = team(open_to_all)
    await reset("team-6")
    await look(gw, "team-6")
    gw, _ = team(open_to_all)
    assert await send(gw, "team-6") == "session_risk"
    # the mailer reads something harmless, so its own file has what it was handed
    assert await refused(gw, "team-6", "get_refund_policy", **AS["mailer"]) is None
    gw.remembered._path("cs-agent", "team-6").unlink()
    gw, _ = team(open_to_all)
    assert await send(gw, "team-6") == "session_risk"
    # passed on once more: it still says who read it, and not everybody it went through
    assert await send(gw, "team-6", "reader") == "session_risk"
    assert receipts(gw)[-1].payload["reason"].count("lookup_order by cs-agent)") == 2


@run
async def test_a_first_agent_whose_past_cannot_be_read_is_not_a_clean_one(team):
    gw, _ = team()
    await reset("team-7")
    await look(gw, "team-7")
    gw.remembered._path("cs-agent", "team-7").write_text("{")
    assert await send(gw, "team-7") == "session_risk"


@run
async def test_an_idle_session_of_the_first_agent_does_not_count(team):
    gw, _ = team()
    await reset("team-8")
    await look(gw, "team-8")
    now = gw.clock()
    gw.clock = gw.remembered.clock = lambda: now + gw.config.session_idle_s + 1
    assert await send(gw, "team-8") is None


@run
async def test_calls_and_keys_stay_with_the_agent_that_made_them(team):
    """Only what was seen goes along: a limit is for one agent, and a key is that agent's."""
    gw, _ = team(
        {"get_refund_policy": {"rate_limit": {"max": 1, "per": "session"}, "authentication": "none"}}
    )
    await reset("team-9")
    assert await refused(gw, "team-9", "get_refund_policy") is None
    assert await refused(gw, "team-9", "get_refund_policy") == "rate_limit"
    assert await refused(gw, "team-9", "get_refund_policy", **AS["mailer"]) is None


@run
async def test_a_policy_without_the_rule_reads_nothing_of_the_others(team, env):  # noqa: F811
    gw, _ = team()
    path = env["dir"] / "policy.yaml"
    text = yaml.safe_load(path.read_text())
    del text["session_risk"]
    path.write_text(json.dumps(text))
    agents = [a.model_dump() for a in gw.config.agents]
    gw, _ = make(env, **{**subject_config(env), "agents": agents}, policy=str(path))
    gw.store.others = None  # a call to it would fail
    await reset("team-10")
    assert len(gw.config.agents) == 3 and await refused(gw, "team-10", "get_session") is None


@run
async def test_a_hand_over_without_the_session_is_said_once(team, caplog):
    open_to_all = {"get_refund_policy": {"authentication": "none"}}
    gw, _ = team(open_to_all)
    await reset("team-13")
    await reset("team-11")
    await reset("team-12")
    await look(gw, "team-11")
    chain = {"X-Subject-Token": token(act={"sub": MAILER, "act": {"sub": ACTOR}})}
    with caplog.at_level(logging.WARNING, "agentrel_gateway"):
        caplog.clear()  # what it says when it starts is about its tools
        await send(gw, "team-11", **chain)
        assert not caplog.records  # the same session: nothing to say
        assert await refused(gw, "team-13", "get_refund_policy") is None
        await send(gw, "team-13", **chain)  # the first one did call here, and there is nothing to pass on
        gw, _ = team(open_to_all)
        caplog.clear()
        await send(gw, "team-11", **chain)  # nor after a restart
        assert not caplog.records
        for _ in range(2):
            await send(gw, "team-12", **chain)
    (said,) = caplog.records
    assert said.getMessage().startswith("mailer works for cs-agent") and "X-Session-Id" in said.getMessage()


@run
async def test_of_the_files_only_live_ones_are_read_and_a_broken_one_counts_as_everything(tmp_path):
    now = [1000.0]
    r = Remembered(tmp_path, load_policy({"id": "p", "tools": {}}), 60, lambda: now[0])
    for c in ("a", "b"):
        r.save(c, "s", Past(SessionState(taint={"reads_private": c})))
    r._path("b", "s").write_bytes(b"\xff")
    os.utime(r._path("b", "s"), (1000, 1000))
    found = await r.others(["a", "b", "nobody"], "s")
    assert found["a"].guard.taint == {"reads_private": "a"} and set(found["b"].guard.taint) == set(BOTH)
    assert set(found) == {"a", "b"}
    now[0] += 61
    assert await r.others(["a", "b"], "s") == {} and r._path("a", "s").exists()  # its own agent removes it
