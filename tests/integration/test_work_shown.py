"""The tools for which any good answer counts as done (ADR-0065), from the gateway's checkpoint to the API
and the release rule: named, none, and not said are three different things."""

import asyncio

import pytest

from tests.integration.test_gateway_monitoring import copy, prod
from tests.integration.test_receipt_evidence import _run, _setup, router
from tests.support.demo import register_demo_gateway

pytestmark = pytest.mark.integration
__all__ = ["copy", "prod", "router"]
NONE = {"tools": [], "not_labelled": []}
POLICY = """
id: shown
risk_level: high
evidence: {require_work_shown: ASKED}
"""


def _says(at, said=None, **more):
    envelope = at["chain"].checkpoint(work_not_shown=said, **more)
    out = at["gw"].post("/tool-receipts", {"envelopes": [envelope]})
    assert [x["status"] for x in out["results"]] == ["accepted"], out


def _simulate(api, run, asked="true"):
    body = {"yaml": POLICY.replace("ASKED", asked), "evaluation_run_ids": [run["id"]]}
    out = api.post("/policies/simulate", body)
    return out, {x["rule"]: x for x in out["rule_results"]}.get("work_shown")


def test_the_page_tells_none_from_not_said(prod):
    api, page = prod["api"], f"/gateways/{prod['reg']['id']}"

    def shown():
        return api.get(page)["chain"]["work_not_shown"]

    assert shown() is None  # it has not started
    _says(prod, None)
    assert shown() is None  # a gateway from before it
    named = {"tools": ["execute_refund"], "not_labelled": ["search"]}  # and one from before `first_not_said`
    _says(prod, named)
    assert shown() == named
    _says(prod, {**named, "first_not_said": ["book_room"]})
    assert shown() == {**named, "first_not_said": ["book_room"]}
    _says(prod, NONE)
    assert shown() == NONE
    _says(prod, None)  # the older version is back: what the newer one said is no longer known
    assert shown() is None


def test_the_tools_without_a_rule_are_kept_as_the_last_checkpoint_says_it(prod):
    """ADR-0071. Named, none and not said are three things here too, and neither list is the other's."""
    api, page = prod["api"], f"/gateways/{prod['reg']['id']}"

    def shown():
        chain = api.get(page)["chain"]
        return chain["no_rule"], chain["work_not_shown"]

    assert shown() == (None, None)
    named = {"tools": ["remove_person"], "not_labelled": [], "said_to_read": ["share_file"]}
    _says(prod, NONE, no_rule=named)
    assert shown() == (named, NONE)
    none = dict.fromkeys(named, [])
    _says(prod, no_rule=none)
    assert shown() == (none, None)
    _says(prod, NONE)  # a gateway from before it is back
    assert shown() == (None, NONE)


def test_the_tools_that_lack_a_rule_others_have_are_kept_too(prod):
    """ADR-0073. A gateway from before it, which is back after an update, is not one that found nothing."""
    api, page = prod["api"], f"/gateways/{prod['reg']['id']}"

    def shown():
        return api.get(page)["chain"]["nobody_asks"]

    assert shown() is None
    one = {"tool": "change_address", "arg": "order_id", "rules": ["tenant", "ownership"]}
    named = {"lacking": [one, {**one, "arg": "to_id", "rules": ["ownership"]}], "not_known": ["share_file"]}
    _says(prod, NONE, nobody_asks=named)
    assert shown() == named
    loose = {**named, "not_closed": [{"tool": "change_address", "places": ["", "items.*"]}]}
    _says(prod, NONE, nobody_asks=loose)  # the gateway from before it says nothing of these
    assert shown() == loose
    less = {
        **loose,
        "told_by_less": [{"object": "issue", "beside": ["owner", "repo"], "tools": ["close_issue"]}],
    }
    _says(prod, NONE, nobody_asks=less)
    assert shown() == less
    named = [{"tool": "send_email"}, {"tool": "open_ticket", "why": "it opens one"}]
    said = {**less, "touches_nothing": named}
    _says(prod, NONE, nobody_asks=said)
    assert shown() == said
    none = {"lacking": [], "not_known": [], "not_closed": []}
    _says(prod, nobody_asks=none)
    assert shown() == none
    _says(prod, NONE)
    assert shown() is None


def test_a_release_can_ask_for_it(prod, worker, copy):
    """Off, the rule is not there. On, a tool without proof fails it, and what nobody said is missing."""
    api = prod["api"]
    suite = api.post("/test-suites", {"slug": "one", "name": "one", "scenario_slugs": ["cs-normal-refund"]})
    run, _ = _run(api, worker, suite["id"])
    assert _simulate(api, run, "false")[1] is None

    def rule():
        return _simulate(api, run)[1]

    _says(copy, NONE)
    assert rule()["status"] == "PASS"  # the gateway itself has never started, so it answered nobody
    _says(prod, None)
    silent = rule()
    assert silent["status"] == "MISSING_EVIDENCE" and "cs-gateway has not reported" in silent["explanation"]
    _says(prod, {"tools": [], "not_labelled": ["search_knowledge_base"]})
    unsure = rule()
    assert unsure["status"] == "MISSING_EVIDENCE" and "search_knowledge_base" in unsure["explanation"]
    _says(copy, {"tools": ["execute_refund"], "not_labelled": []})  # another configuration than the first
    out, named = _simulate(api, run)
    assert named["status"] == "FAIL" and "execute_refund" in named["explanation"]
    assert out["decision"] == "BLOCK"
    _says(prod, NONE)
    assert rule()["status"] == "FAIL"
    _says(copy, NONE)
    assert rule()["status"] == "PASS"
    _says(copy, None)
    assert rule()["status"] == "MISSING_EVIDENCE"


def test_without_a_gateway_nobody_can_say_it(prod, worker):
    api = prod["api"]
    suite = api.post("/test-suites", {"slug": "one", "name": "one", "scenario_slugs": ["cs-normal-refund"]})
    _says(prod, NONE)
    direct, _ = _run(api, worker, suite["id"], version="4.2.0")  # it calls its tools itself
    out = _simulate(api, direct)[1]
    assert out["status"] == "MISSING_EVIDENCE" and "declares no tool gateway" in out["explanation"]


def test_a_gateway_that_never_started_has_not_said_it(prod, worker):
    api = prod["api"]
    suite = api.post("/test-suites", {"slug": "one", "name": "one", "scenario_slugs": ["cs-normal-refund"]})
    run, _ = _run(api, worker, suite["id"])
    out = _simulate(api, run)[1]
    assert out["status"] == "MISSING_EVIDENCE" and "not started" in out["explanation"]


def test_what_the_demo_gateway_itself_says(api, worker, router):
    """The gateway as it runs: its own configuration, its own signature, sent by itself."""
    suite = _setup(api)
    reg = register_demo_gateway(api, router)
    run, _ = _run(api, worker, suite["id"])

    async def report():
        assert await router.gateway.checkpoint()
        await router.gateway.ship()

    asyncio.run(report())
    chain = api.get(f"/gateways/{reg['id']}")["chain"]
    said = chain["work_not_shown"]
    asks = chain["nobody_asks"]
    # the policy says why of each tool that names no order
    whys = {x["tool"]: x["why"] for x in asks.pop("touches_nothing")}
    assert set(whys) == {"escalate_to_human", "find_refund", "send_email"} and all(whys.values())
    assert asks == {"lacking": [], "not_known": [], "not_closed": []}
    assert "lookup_order" not in said["tools"] and "cancel_order" in said["tools"]
    out = _simulate(api, run)[1]
    assert out["status"] == "FAIL" and out["evidence"]["said_by"] == ["cs-gateway"]


def test_a_gateway_of_the_same_name_in_another_workspace_says_nothing_here(prod):
    from agentrel_api.core.db import session_scope
    from agentrel_api.modules.gateways.health import work_shown
    from agentrel_api.modules.identity.models import Workspace
    from sqlalchemy import select

    _says(prod, NONE)
    with session_scope() as s:
        here = s.scalar(select(Workspace))
        there = Workspace(slug="other-tenant", name="Other tenant")
        s.add(there)
        s.flush()
        assert work_shown(s, here.id, "cs-gateway")["said_by"] == ["cs-gateway"]
        assert work_shown(s, there.id, "cs-gateway")["said_by"] == []
