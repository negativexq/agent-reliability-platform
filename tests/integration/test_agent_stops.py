"""ADR-0056: a person stops an agent on the platform; its gateways ask for it and confirm it, signed."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from agentrel_cli.client import ApiError
from agentrel_guardrails import receipts as rc
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.conftest import api_for
from tests.integration.test_tool_receipts import _agent, _key_in

pytestmark = pytest.mark.integration
WHY = {"reason": "refunds nobody asked for"}


@pytest.fixture
def agent(client, api):
    _agent(api)
    found = next(a for a in api.get("/agents") if a["slug"] == "pay-agent")

    def gateway(name: str) -> dict:
        key = Ed25519PrivateKey.generate()
        key_in = {**_key_in(key), "key_id": f"{name}/1"}
        reg = api.post("/gateways", {"name": name, "agent": "pay-agent", "keys": [key_in]})
        return {
            "id": reg["id"],
            "chain": rc.ReceiptChain(name, f"{name}/1", key),
            "send": api_for(client, reg["api_key"]),
        }

    return {"id": found["id"], "at": f"/agents/{found['id']}/stops", "gateway": gateway}


def says(gw, stop_id=None, *, under_way=0, open_=0, later=0):
    held = {"stop_id": str(stop_id), "under_way": under_way, "open": open_} if stop_id else None
    at = datetime.now(UTC) + timedelta(seconds=later)
    r = gw["send"].post("/tool-receipts", {"envelopes": [gw["chain"].checkpoint(at=at, stopped=held)]})
    assert r["results"][0]["status"] == "accepted", r


def test_a_stop_from_the_button_to_the_end(api, agent):
    a, b = agent["gateway"]("gw-a"), agent["gateway"]("gw-b")
    assert a["send"].get("/gateway/stop") == {"stopped": None}
    assert api.get(agent["at"])["active"] is None

    state = api.post(agent["at"], WHY)
    stop = state["active"]
    assert stop["reason"] == WHY["reason"] and stop["stopped_by"] and stop["ended_at"] is None
    assert [(g["name"], g["holds"]) for g in state["gateways"]] == [("gw-a", False), ("gw-b", False)]
    for gw in (a, b):
        told = gw["send"].get("/gateway/stop")["stopped"]
        assert told["id"] == stop["id"] and set(told) == {"id", "at"}  # the reason is for people

    says(a, stop["id"], under_way=2, open_=1)
    first, second = api.get(agent["at"])["gateways"]
    assert (first["holds"], first["under_way"], first["open"]) == (True, 2, 1) and first["said_at"]
    assert second["holds"] is False and second["last_heard_at"] is None
    says(a, stop["id"], later=1)
    assert api.get(agent["at"])["gateways"][0]["under_way"] == 0

    state = api.post(f"{agent['at']}/{stop['id']}/end", {"reason": "the prompt is fixed"})
    assert state["active"] is None and state["gateways"][0]["holds"] is True  # it has yet to say so
    (past,) = state["past"]
    assert past["ended_by"] and past["ended_reason"] == "the prompt is fixed" and past["ended_at"]
    assert a["send"].get("/gateway/stop") == {"stopped": None}
    says(a, later=2)
    assert api.get(agent["at"])["gateways"][0]["holds"] is False

    log = [e for e in api.get("/audit-events")["items"] if e["action"] in ("agent.stop", "agent.go_on")]
    assert [e["action"] for e in log] == ["agent.go_on", "agent.stop"]
    assert log[1]["data"]["reason"] == WHY["reason"] and log[1]["data"]["stop_id"] == stop["id"]


def test_the_agent_list_says_which_one_is_stopped(api, agent):
    agent["gateway"]("gw-a")
    api.post("/agents", {"slug": "other", "name": "Other", "risk_level": "low", "agent_type": "rag"})
    stop = api.post(agent["at"], WHY)["active"]
    listed = {a["slug"]: a["stopped_at"] for a in api.get("/agents")}
    assert listed == {"pay-agent": stop["stopped_at"], "other": None}
    assert api.get(f"/agents/{agent['id']}")["stopped_at"] == stop["stopped_at"]
    api.post(f"{agent['at']}/{stop['id']}/end", WHY)
    assert api.get(f"/agents/{agent['id']}")["stopped_at"] is None


def test_an_agent_without_a_gateway_is_not_shown_as_stopped(api, agent):
    with pytest.raises(ApiError, match="has no tool gateway"):
        api.post(agent["at"], WHY)
    assert api.get(agent["at"]) == {"active": None, "gateways": [], "past": []}


def test_the_first_stop_counts_and_an_old_page_does_not_end_a_newer_one(api, agent):
    agent["gateway"]("gw-a")
    with ThreadPoolExecutor(8) as pool:  # everybody presses the button
        ids = {s["active"]["id"] for s in pool.map(lambda _: api.post(agent["at"], WHY), range(8))}
    assert len(ids) == 1
    first = ids.pop()
    api.post(f"{agent['at']}/{first}/end", WHY)
    second = api.post(agent["at"], {"reason": "again"})["active"]["id"]
    assert second != first
    with pytest.raises(ApiError, match="ended by"):
        api.post(f"{agent['at']}/{first}/end", WHY)
    with pytest.raises(ApiError, match="not found"):
        api.post(f"{agent['at']}/{uuid4()}/end", WHY)
    state = api.get(agent["at"])
    assert state["active"]["id"] == second and [s["id"] for s in state["past"]] == [first]


def test_two_who_press_at_the_same_moment_make_one_stop(api, agent):
    """Both have looked and found none before either wrote it down: the second waits and finds the first."""
    import time

    from agentrel_api.core.db import session_scope
    from agentrel_api.modules.agents.models import Agent

    agent["gateway"]("gw-a")
    with ThreadPoolExecutor(2) as pool:
        with session_scope() as s:
            s.get(Agent, agent["id"], with_for_update=True)
            both = [pool.submit(api.post, agent["at"], {"reason": r}) for r in ("first", "second")]
            time.sleep(0.5)
        ids = {b.result(timeout=20)["active"]["id"] for b in both}
    assert len(ids) == 1


def test_the_stop_of_another_agent_is_not_ended_by_mistake(client, api, agent):
    agent["gateway"]("gw-a")
    other = api.post("/agents", {"slug": "other", "name": "Other", "risk_level": "low", "agent_type": "rag"})
    stop = api.post(agent["at"], WHY)["active"]["id"]
    with pytest.raises(ApiError, match="not found"):
        api.post(f"/agents/{other['id']}/stops/{stop}/end", WHY)
    assert api.get(agent["at"])["active"]["id"] == stop


def test_a_gateway_that_holds_an_older_stop_has_not_confirmed_this_one(api, agent):
    gw = agent["gateway"]("gw-a")
    first = api.post(agent["at"], WHY)["active"]["id"]
    says(gw, first)
    api.post(f"{agent['at']}/{first}/end", WHY)
    api.post(agent["at"], WHY)
    assert api.get(agent["at"])["gateways"][0]["holds"] is False


def test_a_gateway_that_is_registered_later_is_told_as_well(api, agent):
    agent["gateway"]("gw-a")
    stop = api.post(agent["at"], WHY)["active"]["id"]
    assert agent["gateway"]("gw-late")["send"].get("/gateway/stop")["stopped"]["id"] == stop


@pytest.mark.parametrize("reason", ["", "   ", "x" * 501])
def test_a_reason_is_needed(api, agent, reason):
    agent["gateway"]("gw-a")
    with pytest.raises(ApiError):
        api.post(agent["at"], {"reason": reason})
    assert api.get(agent["at"])["active"] is None


@pytest.fixture
def key_of(client, capsys):
    def make(role: str):
        from agentrel_api.seed import create_key

        create_key(f"{role}-of-stops@demo.test", role)
        return api_for(client, capsys.readouterr().out.strip().splitlines()[-1])

    return make


def test_who_may_stop_and_who_may_let_it_go_on(client, api, agent, key_of):
    gw = agent["gateway"]("gw-a")
    viewer, engineer, reviewer = key_of("viewer"), key_of("engineer"), key_of("reviewer")
    automation = api_for(client, api.post("/api-keys", {"name": "watcher", "use": "ci"})["key"])
    of_an_admin = api_for(client, api.post("/api-keys", {"name": "script", "use": "api"})["key"])

    for who in (viewer, gw["send"]):  # the gateway asks, and stops nobody
        with pytest.raises(ApiError) as e:
            who.post(agent["at"], WHY)
        assert e.value.status == 403
    with pytest.raises(ApiError) as e:
        api.get("/gateway/stop")
    assert e.value.status == 403

    for who in (engineer, automation, of_an_admin):
        stop = who.post(agent["at"], WHY)["active"]["id"]
        end = f"{agent['at']}/{stop}/end"
        # a machine may stop it, and only a person who reviews may let it go on
        for not_them in (viewer, engineer, automation, of_an_admin, gw["send"]):
            with pytest.raises(ApiError) as e:
                not_them.post(end, WHY)
            assert e.value.status == 403
        assert api.get(agent["at"])["active"]["id"] == stop
        assert reviewer.post(end, WHY)["active"] is None


def test_another_workspace_neither_sees_nor_stops_it(client, api, agent):
    from agentrel_api.core.auth import generate_key, hash_key
    from agentrel_api.core.db import session_scope
    from agentrel_api.modules.identity.models import ApiKey, Membership, User, Workspace

    raw = generate_key()
    with session_scope() as s:
        ws = Workspace(slug="other-tenant", name="Other tenant")
        user = User(email="admin@other.test", name="Other")
        s.add_all([ws, user])
        s.flush()
        s.add(Membership(workspace_id=ws.id, user_id=user.id, role="admin"))
        s.add(
            ApiKey(
                workspace_id=ws.id,
                user_id=user.id,
                name="k",
                prefix=raw[:12],
                key_hash=hash_key(raw),
                scopes=["*"],
            )
        )
    other = api_for(client, raw)
    assert other.get("/agents") == []
    agent["gateway"]("gw-a")
    stop = api.post(agent["at"], WHY)["active"]["id"]
    for ask in (
        lambda: other.get(agent["at"]),
        lambda: other.post(agent["at"], WHY),
        lambda: other.post(f"{agent['at']}/{stop}/end", WHY),
    ):
        with pytest.raises(ApiError) as e:
            ask()
        assert e.value.status == 404
    assert api.get(agent["at"])["active"]["id"] == stop


def test_no_evaluation_starts_through_the_gateway_of_a_stopped_agent(api, agent):
    """It would refuse every call, and the report would say the agent fails."""
    agent["gateway"]("gw-a")
    adapter = {"type": "http", "endpoint": "http://localhost:8100/invoke"}
    ids = {
        v: api.post(
            f"/agents/{agent['id']}/versions",
            {"version": v, "adapter_config": adapter, "guardrail_config": guardrails},
        )["id"]
        for v, guardrails in (("1.0.0", {"enforcement": {"gateway": "gw-a"}}), ("2.0.0", {}))
    }
    api.post(agent["at"], WHY)
    suite = str(uuid4())
    said = {}
    for v, vid in ids.items():
        with pytest.raises(ApiError) as e:  # there is no such suite: how far it gets is what counts
            api.post("/evaluation-runs", {"agent_version_id": vid, "suite_id": suite})
        said[v] = str(e.value)
    assert "stopped" in said["1.0.0"] and "stopped" not in said["2.0.0"], said
