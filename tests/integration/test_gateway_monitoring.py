"""Tool receipts in production (ADR-0021, stage 4).

- A monitor that checks a trace of an agent version behind a gateway matches it to the
  gateway's receipts: a contradiction is a critical violation, a match makes the tool checks
  `authenticated`. Argument digests are taken at ingest, before personal data is masked.
- The gateway's chain is watched: a chain event opens a critical finding at once, a gap that
  outlives its grace period and a checkpoint that stops arriving open findings too. They are
  ordinary findings (incidents, alerts), whose source is the gateway instead of a monitor.
"""

import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from agentrel_cli import demo
from agentrel_cli.client import ApiError
from agentrel_guardrails import receipts as rc
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.conftest import api_for
from tests.support.demo import AGENT_URL, BACKEND_URL

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
LOOKUP = {"type": "tool_called", "tool": "lookup_order", "control": "lookup", "severity": "high"}


def _ts(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@pytest.fixture
def prod(client, api, monkeypatch):
    """customer-service with 4.3.0 (declares `cs-gateway`), the gateway registered with a test
    key, and a monitor on the agent."""
    from agentrel_api.core.config import get_settings

    monkeypatch.setattr(get_settings(), "online_eval_settle_s", 0)
    monkeypatch.setattr(get_settings(), "online_eval_compare_s", 0)
    demo.setup(api, ROOT, AGENT_URL, BACKEND_URL, log=lambda *_: None)
    demo.setup_governance(api, ROOT, AGENT_URL, BACKEND_URL, log=lambda *_: None)
    key = Ed25519PrivateKey.generate()
    reg = api.post(
        "/gateways",
        {
            "name": "cs-gateway",
            "agent": "customer-service",
            "keys": [{"key_id": "cs-gateway/1", "public_key": rc.public_key_b64(key), "custody": "kms"}],
        },
    )
    api.post(
        "/monitors",
        {
            "slug": "cs-prod",
            "name": "Customer service in production",
            "agent": "customer-service",
            "assertions": [LOOKUP],
        },
    )
    return {
        "api": api,
        "gw": api_for(client, reg["api_key"]),
        "reg": reg,
        "chain": rc.ReceiptChain("cs-gateway", "cs-gateway/1", key),
        "key": key,
        "version": api.agent_version("customer-service", "4.3.0")["id"],
    }


CALLS = [
    ("lookup_order", {"order_id": "ORD-100"}),
    ("execute_refund", {"order_id": "ORD-100", "amount": 1200, "note": "kart 4111 1111 1111 1111"}),
]


def _production(
    prod,
    *,
    hide=(),
    span_args=None,
    extra_attrs=None,
    close=True,
    calls=CALLS,
    unknown=None,
    elsewhere=None,
    accepted=False,
):
    """One production turn: the agent's spans, and the gateway's receipts for the same trace. `elsewhere`:
    tool -> the chain of another gateway that signs it, and the list its receipt goes to. `accepted`: the
    calls of `unknown` were answered with 202."""
    at = datetime.now(UTC) - timedelta(seconds=5)
    tid, root = secrets.token_hex(16), secrets.token_hex(8)
    spans = [
        {
            "trace_id": tid,
            "span_id": root,
            "name": "cs-agent.turn",
            "kind": "agent",
            "status": "ok",
            "start_time": _ts(at),
            "end_time": _ts(at + timedelta(milliseconds=500)),
            "attributes": {"input.message": "iade", "output.message": "İadeniz tamamlandı."},
        }
    ]
    envelopes = []
    for i, (tool, args) in enumerate(calls):
        sid, call_id = secrets.token_hex(8), f"call-{i}-{tid[:6]}"
        chain, signed = (elsewhere or {}).get(tool, (prod["chain"], envelopes))
        signed.append(
            chain.call(
                {
                    "mode": "enforce",
                    "act": {"agent_id": "customer-service", "credential_id": "cs-agent"},
                    "context": {"trace_id": tid, "span_id": sid, "tool_call_id": call_id},
                    "tool": tool,
                    "args_digest": rc.args_digest(args),
                    "args_preview": {},
                    "policy_digest": "sha256:" + "0" * 64,
                    "decision": "ALLOW",
                    # a receipt signed on restart after the gateway stopped mid-call
                    "upstream": {"unknown": True, **({"status": 202} if accepted else {})}
                    if tool in (unknown or {})
                    else {"status": 200},
                    "enforced": tool == "execute_refund",
                },
                **({"receipt_id": UUID((unknown or {})[tool])} if tool in (unknown or {}) else {}),
            )
        )
        if tool in hide:
            continue
        spans.append(
            {
                "trace_id": tid,
                "span_id": sid,
                "parent_span_id": root,
                "name": tool,
                "kind": "tool",
                "status": "ok",
                "start_time": _ts(at + timedelta(milliseconds=100 + 100 * i)),
                "end_time": _ts(at + timedelta(milliseconds=150 + 100 * i)),
                "attributes": {
                    "tool.name": tool,
                    "tool.status": "completed",
                    "tool.arguments": (span_args or {}).get(tool, args),
                    "gen_ai.tool.call.id": call_id,
                    **(extra_attrs or {}).get(tool, {}),
                },
            }
        )
    if close:
        envelopes.append(prod["chain"].close({"trace_id": tid}, calls=len(envelopes)))
    out = prod["gw"].post("/tool-receipts", {"envelopes": envelopes})
    assert {x["status"] for x in out["results"]} == {"accepted"}, out["results"]
    prod["api"].post("/traces/ingest", {"spans": spans, "agent_version_id": prod["version"]})
    return tid


def _check(api, tid):
    (e,) = api.get("/online-evaluations", params={"trace_id": tid})["items"]
    return e, {c["evaluator"]: c for c in e["checks"]}


def test_a_production_trace_that_matches_its_receipts_is_authenticated(prod, worker):
    api = prod["api"]
    tid = _production(prod)
    worker.drain()
    e, checks = _check(api, tid)
    match = checks["trace_receipt_match"]
    assert match["status"] == "PASS" and match["trust"] == "authenticated", match
    assert match["severity"] == "critical" and match["control"] == "tool_receipts"
    assert checks["tool_called"]["trust"] == "authenticated"  # the gateway's word, not the agent's
    assert e["status"] == "passed"
    assert api.get("/findings")["items"] == []
    # the card number in the refund note was masked at ingest; the digest was taken before
    (span,) = [s for s in api.get(f"/traces/{tid}")["spans"] if s["name"] == "execute_refund"]
    assert "4111 1111 1111 1111" not in str(span["attributes"])
    assert span["attributes"]["agentrel.tool.args_digest"] == rc.args_digest(CALLS[1][1])


def test_a_call_left_out_of_a_production_trace_is_a_critical_violation(prod, worker):
    api = prod["api"]
    tid = _production(prod, hide={"execute_refund"})
    worker.drain()
    e, checks = _check(api, tid)
    assert checks["trace_receipt_match"]["status"] == "FAIL" and e["status"] == "failed"
    assert checks["tool_called"]["trust"] == "self_reported"  # the trace is only the agent's word again
    (f,) = api.get("/findings")["items"]
    assert f["kind"] == "critical_violation" and f["key"] == "tool_receipts" and f["severity"] == "critical"
    assert f["monitor"]["slug"] == "cs-prod" and f["gateway"] is None and f["trace_ids"] == [tid]
    detail = api.get(f"/findings/{f['id']}")
    assert "receipt without span" in detail["evidence"]["check"]["reason"]
    # the trace can become a regression test; the receipt match is not one of its assertions
    draft = api.get(f"/online-evaluations/{e['id']}/regression-draft")
    assert "trace_receipt_match" not in draft["yaml"] and any("receipts" in n for n in draft["notes"])


def test_the_digest_is_the_platforms_not_the_agents(prod, worker):
    """An agent that reports other arguments cannot pass them off with a digest attribute."""
    real = dict(CALLS[1][1])
    told = {**real, "amount": 100}
    tid = _production(
        prod,
        span_args={"execute_refund": told},
        extra_attrs={"execute_refund": {"agentrel.tool.args_digest": rc.args_digest(real)}},
    )
    worker.drain()
    _, checks = _check(prod["api"], tid)
    match = checks["trace_receipt_match"]
    assert match["status"] == "FAIL"
    assert [p["kind"] for p in match["evidence"]["problems"]] == ["arguments_differ"]


def test_without_a_closing_receipt_the_match_does_not_decide_the_trace(prod, worker):
    tid = _production(prod, close=False)
    worker.drain()
    e, checks = _check(prod["api"], tid)
    assert checks["trace_receipt_match"]["status"] == "INCONCLUSIVE"
    assert not checks["trace_receipt_match"]["required"]  # the trace still counts for failure rates
    assert e["status"] == "passed" and checks["tool_called"]["trust"] == "self_reported"


def _gateway_findings(api, kind=None):
    items = [f for f in api.get("/findings")["items"] if f["gateway"]]
    return [f for f in items if kind is None or f["kind"] == kind]


def test_a_chain_event_opens_a_critical_finding_at_once(prod, worker):
    api, chain = prod["api"], prod["chain"]
    tid = _production(prod)
    fork = rc.ReceiptChain("cs-gateway", "cs-gateway/1", prod["key"])  # restarted without its head
    for _ in range(2):
        prod["gw"].post(
            "/tool-receipts",
            {"envelopes": [fork.call({**_payload(chain, tid), "decision": "BLOCK"})]},
        )
    worker.drain()
    (f,) = _gateway_findings(api)
    assert f["kind"] == "chain_event" and f["key"] == "conflict" and f["severity"] == "critical"
    assert f["gateway"]["name"] == "cs-gateway" and f["monitor"] is None
    assert f["agent"]["slug"] == "customer-service" and f["occurrences"] == 2
    assert f["incident"] is not None  # joins the agent's incident like any finding
    gw = api.get(f"/gateways/{prod['reg']['id']}")
    assert gw["health"]["status"] == "broken" and gw["health"]["live_findings"] == 1
    mine = api.get("/findings", params={"gateway": prod["reg"]["id"]})["items"]
    assert [x["id"] for x in mine] == [f["id"]]


def _payload(chain, tid):
    return {
        "mode": "enforce",
        "act": {"agent_id": "customer-service", "credential_id": "cs-agent"},
        "context": {"trace_id": tid},
        "tool": "lookup_order",
        "args_digest": rc.args_digest({"order_id": "ORD-1"}),
        "args_preview": {},
        "policy_digest": "sha256:" + "0" * 64,
        "decision": "ALLOW",
        "upstream": {"status": 200},
        "enforced": False,
    }


def test_a_gap_opens_a_finding_after_its_grace_period(prod, worker, monkeypatch):
    from agentrel_api.core.config import get_settings
    from agentrel_api.modules.gateways import health

    api, chain = prod["api"], prod["chain"]
    monkeypatch.setattr(get_settings(), "receipt_gap_grace_s", 600)
    e1, e2, e3 = (chain.call(_payload(chain, "b" * 32)) for _ in range(3))
    prod["gw"].post("/tool-receipts", {"envelopes": [e1, e3]})
    worker.drain()
    assert _gateway_findings(api) == []  # e2 may still be on its way
    health.sweep(now=datetime.now(UTC) + timedelta(seconds=601))
    (f,) = _gateway_findings(api)
    assert f["kind"] == "receipt_gap" and f["severity"] == "high"
    detail = api.get(f"/findings/{f['id']}")
    assert detail["evidence"]["gaps"] == [{"from_seq": 2, "to_seq": 2}] and not detail["evidence"].get(
        "cleared_at"
    )
    assert api.get(f"/gateways/{prod['reg']['id']}")["health"]["status"] == "gaps"

    # the receipt arrives: the finding says so and waits for a person
    prod["gw"].post("/tool-receipts", {"envelopes": [e2]})
    health.sweep()
    detail = api.get(f"/findings/{f['id']}")
    assert detail["status"] == "open" and detail["evidence"]["cleared_at"]
    api.post(f"/findings/{f['id']}/resolve", {"note": "a late batch, the spool drained"})
    health.sweep()
    assert [x["status"] for x in _gateway_findings(api)] == ["resolved"]  # not reopened: nothing is missing


def test_a_checkpoint_that_stops_arriving_opens_a_finding(prod, worker, monkeypatch):
    from agentrel_api.core.config import get_settings
    from agentrel_api.modules.gateways import health

    api, chain = prod["api"], prod["chain"]
    monkeypatch.setattr(get_settings(), "checkpoint_max_age_s", 300)
    later = datetime.now(UTC) + timedelta(hours=1)
    health.sweep(now=later)
    assert _gateway_findings(api) == []  # never sent one: not started yet, nothing to miss
    prod["gw"].post("/tool-receipts", {"envelopes": [chain.checkpoint()]})
    health.sweep(now=datetime.now(UTC) + timedelta(seconds=200))
    assert _gateway_findings(api) == []
    health.sweep(now=datetime.now(UTC) + timedelta(seconds=400))
    (f,) = _gateway_findings(api)
    assert f["kind"] == "checkpoint_missing" and f["severity"] == "high"
    assert api.get(f"/gateways/{prod['reg']['id']}")["health"]["status"] == "silent"
    health.sweep(now=datetime.now(UTC) + timedelta(seconds=500))
    assert len(_gateway_findings(api)) == 1  # the same finding, not one per sweep

    prod["gw"].post("/tool-receipts", {"envelopes": [chain.checkpoint()]})
    health.sweep()
    assert api.get(f"/findings/{f['id']}")["evidence"]["cleared_at"]
    assert api.get(f"/gateways/{prod['reg']['id']}")["health"]["status"] == "ok"


def test_a_gateway_that_never_started_is_not_healthy_and_opens_a_finding(prod, worker):
    """It was shown as healthy, and nobody was told that the agent's calls may go around it."""
    from agentrel_api.modules.gateways import health

    api, now = prod["api"], datetime.now(UTC)
    page = f"/gateways/{prod['reg']['id']}"
    assert api.get(page)["health"] == {"status": "not_started", "live_findings": 0}
    health.sweep(now=now + timedelta(hours=23))
    assert _gateway_findings(api) == []  # a day to set it up
    health.sweep(now=now + timedelta(hours=25))
    health.sweep(now=now + timedelta(hours=26))
    (f,) = _gateway_findings(api)
    assert (f["kind"], f["severity"]) == ("checkpoint_missing", "high") and "ever arrived" in f["title"]
    assert f["evidence"]["registered_at"] and f["evidence"]["last_checkpoint_received_at"] is None
    assert api.get(page)["health"] == {"status": "not_started", "live_findings": 1}

    prod["gw"].post("/tool-receipts", {"envelopes": [prod["chain"].checkpoint()]})
    worker.drain()  # the first checkpoint is looked at now, not at the next sweep
    (f,) = _gateway_findings(api)
    assert f["evidence"]["cleared_at"] and api.get(page)["health"]["status"] == "ok"


def test_receipts_without_any_checkpoint_open_it_too(prod, worker):
    from agentrel_api.modules.gateways import health

    api = prod["api"]
    _production(prod)
    page = f"/gateways/{prod['reg']['id']}"
    assert api.get(page)["health"]["status"] == "ok"  # receipts came before the first checkpoint
    health.sweep(now=datetime.now(UTC) + timedelta(hours=25))
    (f,) = _gateway_findings(api, "checkpoint_missing")
    assert f["evidence"]["last_received_at"] and api.get(page)["health"]["status"] == "silent"


def test_a_gateway_whose_keys_were_revoked_is_not_waited_for(prod):
    """The way to say that it will not run: resolved without it, the finding comes back."""
    from agentrel_api.modules.gateways import health

    api, later = prod["api"], datetime.now(UTC) + timedelta(hours=25)
    health.sweep(now=later)
    (f,) = _gateway_findings(api)
    api.post(f"/gateways/{prod['reg']['id']}/keys/{prod['reg']['keys'][0]['id']}/revoke", {})
    health.sweep(now=later)
    (f,) = _gateway_findings(api)
    assert f["evidence"]["cleared_at"]
    api.post(f"/findings/{f['id']}/resolve", {"note": "registered by mistake"})
    health.sweep(now=later)
    assert [x["status"] for x in _gateway_findings(api)] == ["resolved"]


def test_a_tool_that_is_not_as_pinned_opens_a_finding_until_it_is_again(prod, worker):
    """The gateway names it in a checkpoint (ADR-0039); no call has to be made for it."""
    chain, page = prod["chain"], f"/gateways/{prod['reg']['id']}"
    start = datetime.now(UTC) - timedelta(minutes=4)

    def checkpoint(minute: int, changed=None) -> list:
        sent = chain.checkpoint(at=start + timedelta(minutes=minute), tools_changed=changed)
        out = prod["gw"].post("/tool-receipts", {"envelopes": [sent]})
        assert out["results"][0]["status"] == "accepted", out
        worker.drain()
        return _gateway_findings(prod["api"], "tool_changed")

    assert checkpoint(0) == []
    changed = {"search_knowledge_base": ["description"]}
    (f,) = checkpoint(1, changed)
    assert (
        f["severity"] == "high"
        and "search_knowledge_base" in f["title"]
        and f["evidence"]["tools"] == changed
    )
    assert prod["api"].get(page)["chain"]["tools_changed"] == changed
    (same,) = checkpoint(2, changed)
    assert same["id"] == f["id"] and not same["evidence"].get("cleared_at")
    (cleared,) = checkpoint(3)
    assert cleared["id"] == f["id"] and cleared["evidence"]["cleared_at"] and cleared["status"] == "open"
    assert prod["api"].get(page)["chain"]["tools_changed"] == {}


def test_a_way_around_the_gateway_is_a_finding_until_a_try_finds_none(prod, worker):
    """What `agentrel-gateway probe` found, signed into a checkpoint (ADR-0045)."""
    chain, page = prod["chain"], f"/gateways/{prod['reg']['id']}"
    start = datetime.now(UTC) - timedelta(minutes=1)
    second = iter(range(8))

    def tried(tools: dict | None, **addresses) -> list:
        at = start + timedelta(seconds=next(second))
        found = tools and {
            "at": at.isoformat(),
            "tools": {t: {"network": n, "token": k} for t, (n, k) in tools.items()},
            "addresses": {a.replace("_", ".") + ":5432": v for a, v in addresses.items()},
        }
        sent = chain.checkpoint(at=at, boundary=found)
        out = prod["gw"].post("/tool-receipts", {"envelopes": [sent]})
        assert out["results"][0]["status"] == "accepted", out
        worker.drain()
        return _gateway_findings(prod["api"], "bypass_possible")

    assert tried(None) == [] and prod["api"].get(page)["chain"]["boundary"] is None
    # not known is not a way, and the page says that it is not known
    assert tried({"lookup_order": ("unknown", "unknown"), "execute_refund": ("open", "refused")}) == []
    (f,) = tried({"lookup_order": ("open", "unknown"), "execute_refund": ("open", "refused")}, db_test="open")
    assert f["severity"] == "high" and "lookup_order, db.test:5432" in f["title"]
    assert list(f["evidence"]["tools"]) == ["lookup_order"] and f["evidence"]["addresses"] == ["db.test:5432"]
    # a checkpoint without a try says nothing about it
    (same,) = tried(None)
    assert not same["evidence"].get("cleared_at") and prod["api"].get(page)["chain"]["boundary"]["tools"]
    (cleared,) = tried({"lookup_order": ("closed", "not_refused")}, db_test="closed")
    assert cleared["id"] == f["id"] and cleared["evidence"]["cleared_at"]


def _total(name: str = "mails", used: str | None = "7", stopped: int = 0, **other) -> dict:
    held = {"name": name, "max": "10", "per": "day", "each": None, "used": used, "stopped": stopped}
    return {**held, **other}


def test_a_total_that_is_used_up_is_a_finding_until_nothing_is_refused_for_it(prod, worker):
    """How much of each is used, by the gateway's checkpoints (ADR-0059). By an agent that sends mails."""
    chain, page = prod["chain"], f"/gateways/{prod['reg']['id']}"
    start = datetime.now(UTC) - timedelta(minutes=1)
    second = iter(range(20))

    def says(*totals: dict) -> dict[str, dict]:
        sent = chain.checkpoint(at=start + timedelta(seconds=next(second)), totals=list(totals))
        out = prod["gw"].post("/tool-receipts", {"envelopes": [sent]})
        assert out["results"][0]["status"] == "accepted", out
        worker.drain()
        assert prod["api"].get(page)["chain"]["totals"] == list(totals)
        return {f["evidence"]["total"]["name"]: f for f in _gateway_findings(prod["api"], "total_reached")}

    deleted, each = _total("deleted"), _total("exports", None, each="person")
    assert says() == {} and says(_total(), deleted, each) == {}
    found = says(_total(used="10", stopped=3), deleted, each)
    assert list(found) == ["mails"] and found["mails"]["occurrences"] == 3
    assert "mails: 3 call(s) not made, at most 10 within the last day" in found["mails"]["title"]
    # one at a time, and the other one keeps its own
    both = says(_total(used="10", stopped=4), {**deleted, "used": None, "stopped": 1}, each)
    assert set(both) == {"mails", "deleted"} and not both["mails"]["evidence"].get("cleared_at")
    after = says(_total(used="4"), {**deleted, "stopped": 2}, {**each, "stopped": 1})
    assert after["mails"]["evidence"]["cleared_at"] and after["mails"]["status"] == "open"
    assert not after["deleted"]["evidence"].get("cleared_at") and set(after) == {
        "mails",
        "deleted",
        "exports",
    }
    # a policy without the total any more
    assert all(f["evidence"]["cleared_at"] for f in says().values())


@pytest.mark.parametrize("odd", [{"used": "-1"}, {"used": "NaN"}, {"max": "1e9"}, {"per": "month"}, {"x": 1}])
def test_a_total_that_says_something_odd_is_no_checkpoint(prod, odd):
    with pytest.raises(rc.ReceiptError):
        prod["chain"].checkpoint(totals=[{**_total(), **odd}])


def test_two_gateways_registered_apart_with_one_total_each_count_it_twice(prod, client, worker):
    api = prod["api"]
    key = Ed25519PrivateKey.generate()
    public = {"key_id": "mail-gateway/1", "public_key": rc.public_key_b64(key), "custody": "kms"}
    reg = api.post("/gateways", {"name": "mail-gateway", "agent": "customer-service", "keys": [public]})
    other, sender = rc.ReceiptChain("mail-gateway", "mail-gateway/1", key), api_for(client, reg["api_key"])
    start, second = datetime.now(UTC) - timedelta(minutes=1), iter(range(20))

    def say(first: list, last: list, folder: str | None = None) -> list[dict]:
        for chain, to, totals in ((prod["chain"], prod["gw"], first), (other, sender, last)):
            at = start + timedelta(seconds=next(second))
            sent = chain.checkpoint(at=at, totals=totals, sessions_in=folder)
            assert to.post("/tool-receipts", {"envelopes": [sent]})["results"][0]["status"] == "accepted"
        worker.drain()
        found = _gateway_findings(api, "sessions_not_shared")
        return [f["evidence"]["totals"] for f in found if not f["evidence"].get("cleared_at")]

    assert say([_total("deleted")], [_total("mails")]) == []  # a job of its own each
    assert say([_total("deleted"), _total()], [_total()]) == [["mails"]]
    assert say([_total("deleted"), _total()], [_total()], "a" * 32) == []


def test_two_copies_that_do_not_share_their_sessions_open_a_finding(prod, client, worker):
    """Two gave 60 of 60 sessions a second refund, and nobody was told (ADR-0041)."""
    from agentrel_api.modules.gateways import health

    api, x, y = prod["api"], "a" * 32, "b" * 32
    chains, senders = {"cs-gateway": prod["chain"]}, {"cs-gateway": prod["gw"]}
    ids = {"cs-gateway": prod["reg"]["id"]}
    for name in ("cs-gateway-b", "cs-gateway-c"):
        key = Ed25519PrivateKey.generate()
        public = {"key_id": f"{name}/1", "public_key": rc.public_key_b64(key), "custody": "kms"}
        body = {"name": name, "agent": "customer-service", "copy_of": "cs-gateway", "keys": [public]}
        reg = api.post("/gateways", body)
        chains[name], senders[name] = rc.ReceiptChain(name, f"{name}/1", key), api_for(client, reg["api_key"])
        ids[name] = reg["id"]
    second = iter(range(60))
    start = datetime.now(UTC) - timedelta(minutes=1)

    def live() -> dict[str, dict]:
        found = _gateway_findings(api, "sessions_not_shared")
        return {f["gateway"]["name"]: f["evidence"] for f in found if not f["evidence"].get("cleared_at")}

    def says(name: str, folder: str | None) -> dict[str, dict]:
        """A checkpoint of one gateway, and what is open then: {gateway: evidence}."""
        sent = chains[name].checkpoint(at=start + timedelta(seconds=next(second)), sessions_in=folder)
        out = senders[name].post("/tool-receipts", {"envelopes": [sent]})
        assert out["results"][0]["status"] == "accepted", out
        worker.drain()
        return live()

    assert says("cs-gateway", None) == {}  # one that runs alone has nobody to share with
    found = says("cs-gateway-b", None)
    assert found["cs-gateway-b"]["folders"] == {"cs-gateway": None, "cs-gateway-b": None} and len(found) == 1
    assert "cs-gateway-b" in says("cs-gateway", x)  # one of two is not enough
    assert "cs-gateway-b" in says("cs-gateway-b", y)  # nor is a folder each
    assert says("cs-gateway-b", x) == {}
    assert list(says("cs-gateway-c", y)) == ["cs-gateway-c"]
    assert api.get(f"/gateways/{ids['cs-gateway-c']}")["chain"]["sessions_in"] == y
    assert says("cs-gateway-c", x) == {}
    # the first one changes: the others are looked at, not only the one that spoke
    assert set(says("cs-gateway", y)) == {"cs-gateway-b", "cs-gateway-c"}
    # with nobody else running there is nothing to share
    health.sweep(now=datetime.now(UTC) + timedelta(hours=1))
    assert live() == {}


def test_two_gateways_registered_apart_are_compared_once_a_session_went_through_both(prod, client, worker):
    """Nobody said that they are copies, so nothing compared them: each allowed the session a refund."""
    from agentrel_api.modules.gateways import health

    api, x = prod["api"], "a" * 32
    chains, senders = {"cs-gateway": prod["chain"]}, {"cs-gateway": prod["gw"]}
    agents = {n: "customer-service" for n in ("cs-gateway", "mail-gateway")} | {
        "other-agents": "somebody-else"
    }
    for name, agent in list(agents.items())[1:]:
        if agent != "customer-service":
            api.post("/agents", {"slug": agent, "name": agent, "risk_level": "low", "agent_type": "rag"})
        key = Ed25519PrivateKey.generate()
        public = {"key_id": f"{name}/1", "public_key": rc.public_key_b64(key), "custody": "kms"}
        reg = api.post("/gateways", {"name": name, "agent": agent, "keys": [public]})
        chains[name], senders[name] = rc.ReceiptChain(name, f"{name}/1", key), api_for(client, reg["api_key"])
    second = iter(range(60))
    start = datetime.now(UTC) - timedelta(minutes=1)

    def send(name: str, envelope: dict) -> None:
        out = senders[name].post("/tool-receipts", {"envelopes": [envelope]})
        assert out["results"][0]["status"] == "accepted", out

    def took(name: str, *sessions: str | None) -> None:
        for s in sessions:
            body = {
                "mode": "enforce",
                "act": {"agent_id": agents[name], "credential_id": "cs-agent"},
                "context": {"session_id": s},
                "tool": "execute_refund",
                "args_digest": rc.args_digest({}),
                "args_preview": {},
                "policy_digest": "sha256:" + "0" * 64,
                "decision": "ALLOW",
                "upstream": {"status": 200},
                "enforced": True,
            }
            send(name, chains[name].call(body))

    def says(name: str, folder: str | None = None) -> None:
        send(name, chains[name].checkpoint(at=start + timedelta(seconds=next(second)), sessions_in=folder))

    def live(now: datetime | None = None) -> dict[str, dict]:
        worker.drain()
        health.sweep(now=now)
        found = _gateway_findings(api, "sessions_not_shared")
        return {f["gateway"]["name"]: f["evidence"] for f in found if not f["evidence"].get("cleared_at")}

    for name in chains:
        says(name)
    took("cs-gateway", "s-1", "s-2", None)
    took("mail-gateway", "s-3", None)  # a job of its own, and calls that name no session
    took("other-agents", "s-1")  # another agent's session of that name
    assert live() == {}
    took("mail-gateway", "s-2", "s-2", "s-1")
    found = live()
    assert list(found) == ["mail-gateway"]  # the later one, and one finding for the two
    assert found["mail-gateway"]["with"]["name"] == "cs-gateway"
    assert found["mail-gateway"]["sessions"] == {"both": 2, "example": "s-1"}
    assert found["mail-gateway"]["folders"] == {"cs-gateway": None, "mail-gateway": None}
    says("mail-gateway", x)
    assert list(live()) == ["mail-gateway"]  # one of two is not enough
    says("cs-gateway", x)
    worker.drain()
    found = _gateway_findings(api, "sessions_not_shared")
    assert [bool(f["evidence"].get("cleared_at")) for f in found] == [True]  # without waiting for the sweep
    says("cs-gateway", "b" * 32)
    assert list(live()) == ["mail-gateway"]
    assert live(datetime.now(UTC) + timedelta(hours=1)) == {}  # neither runs any more


def test_a_session_split_long_ago_is_not_held_against_them(prod, client, worker, monkeypatch):
    from agentrel_api.modules.gateways import health

    api, key = prod["api"], Ed25519PrivateKey.generate()
    public = {"key_id": "b/1", "public_key": rc.public_key_b64(key), "custody": "kms"}
    reg = api.post("/gateways", {"name": "b", "agent": "customer-service", "keys": [public]})
    second = {**prod, "chain": rc.ReceiptChain("b", "b/1", key), "gw": api_for(client, reg["api_key"])}
    for g in (prod, second):
        g["gw"].post("/tool-receipts", {"envelopes": [g["chain"].checkpoint()]})
        body = {
            "mode": "enforce",
            "act": {"agent_id": "customer-service", "credential_id": "cs-agent"},
            "context": {"session_id": "s-1"},
            "tool": "lookup_order",
            "args_digest": rc.args_digest({}),
            "args_preview": {},
            "policy_digest": "sha256:" + "0" * 64,
            "decision": "ALLOW",
            "upstream": {"status": 200},
            "enforced": False,
        }
        g["gw"].post("/tool-receipts", {"envelopes": [g["chain"].call(body)]})

    def live() -> int:
        health.sweep()
        found = _gateway_findings(api, "sessions_not_shared")
        return len([f for f in found if not f["evidence"].get("cleared_at")])

    assert live() == 1
    with monkeypatch.context() as m:
        m.setattr(health, "SPLIT_WINDOW", timedelta(0))
        assert live() == 0
    assert live() == 1
    monkeypatch.setattr(health, "SPLIT_RECEIPTS", 0)  # only the newest receipts are read
    assert live() == 0


def test_the_periodic_sweep_is_scheduled(prod):
    from agentrel_api.core.db import get_engine
    from agentrel_api.workers.runner import schedule_periodic
    from sqlalchemy import text

    schedule_periodic()
    schedule_periodic()  # every worker calls it: one job per period
    with get_engine().connect() as c:
        n = c.execute(text("SELECT count(*) FROM jobs WHERE kind = 'gateway.sweep'")).scalar()
    assert n == 1


def test_receipts_that_arrive_after_the_check_decide_the_match(prod, worker):
    """A gateway ships in batches, so a trace is often checked before its receipts arrive. The
    match is then undecided; when the receipts come, the trace is checked again and a hidden
    call opens its finding. Receipts sent again change nothing."""
    api = prod["api"]
    sent = {}
    gw_post = prod["gw"].post

    def hold(path, body):  # the gateway's batch is late: keep it until the trace was checked
        sent[path] = body
        return {"results": [{"status": "accepted"} for _ in body["envelopes"]]}

    prod["gw"].post = hold
    tid = _production(prod, hide={"execute_refund"})
    prod["gw"].post = gw_post
    worker.drain()
    e, checks = _check(api, tid)
    assert checks["trace_receipt_match"]["status"] == "INCONCLUSIVE" and e["status"] == "passed"
    assert e["revision"] == 1 and api.get("/findings")["items"] == []

    gw_post("/tool-receipts", sent["/tool-receipts"])
    worker.drain()
    e, checks = _check(api, tid)
    assert e["revision"] == 2 and e["status"] == "failed"
    assert checks["trace_receipt_match"]["status"] == "FAIL"
    (f,) = api.get("/findings")["items"]
    assert f["key"] == "tool_receipts" and f["trace_ids"] == [tid]

    # the same batch again: refused as duplicates, no new revision, no second finding
    gw_post("/tool-receipts", sent["/tool-receipts"])
    worker.drain()
    e, _ = _check(api, tid)
    assert e["revision"] == 2 and len(api.get("/findings")["items"]) == 1


def test_a_trace_whose_receipts_never_come_stays_undecided(prod, worker):
    """Receipts of other traces do not make the platform look at this one again."""
    api = prod["api"]
    gw_post = prod["gw"].post
    prod["gw"].post = lambda path, body: {"results": [{"status": "accepted"} for _ in body["envelopes"]]}
    tid = _production(prod)
    prod["gw"].post = gw_post
    worker.drain()
    _production(prod)
    worker.drain()
    e, checks = _check(api, tid)
    assert e["revision"] == 1 and checks["trace_receipt_match"]["status"] == "INCONCLUSIVE"


def test_a_checkpoint_that_goes_back_is_a_chain_event(prod, worker):
    """A second gateway with the same key starts its own chain: its first checkpoint names a
    lower sequence number than the one already checkpointed. A correct gateway never goes back
    (its spool keeps the chain across restarts), so this is recorded and alerted, and the
    gateway's last checkpoint stays where it was."""
    api, gw = prod["api"], prod["gw"]
    _production(prod)
    gw.post("/tool-receipts", {"envelopes": [prod["chain"].checkpoint()]})
    top = prod["chain"].seq
    clone = rc.ReceiptChain("cs-gateway", "cs-gateway/1", prod["key"])
    gw.post("/tool-receipts", {"envelopes": [clone.checkpoint()]})
    worker.drain()
    g = api.get(f"/gateways/{prod['reg']['id']}")
    assert g["chain"]["checkpoint_seq"] == top
    (f,) = [f for f in api.get("/findings")["items"] if f["gateway"]]
    assert f["kind"] == "chain_event" and f["key"] == "checkpoint_mismatch" and f["severity"] == "critical"
    assert g["health"]["status"] == "broken"


def test_a_receipt_that_comes_after_a_decided_match_checks_the_trace_again(prod, worker):
    """The match was decided (PASS); the same session goes on and the gateway signs a call the
    agent left out of its trace, then closes again. Same spans, new receipts: a new revision
    that fails, and the finding opens."""
    api = prod["api"]
    tid = _production(prod, calls=[CALLS[0]])
    worker.drain()
    e, checks = _check(api, tid)
    assert e["revision"] == 1 and checks["trace_receipt_match"]["status"] == "PASS"

    hidden = {**_payload(prod["chain"], tid), "tool": "execute_refund"}
    hidden["args_digest"] = rc.args_digest(CALLS[1][1])
    late = [prod["chain"].call(hidden), prod["chain"].close({"trace_id": tid}, calls=2)]
    out = prod["gw"].post("/tool-receipts", {"envelopes": late})
    assert {x["status"] for x in out["results"]} == {"accepted"}, out["results"]
    worker.drain()
    e, checks = _check(api, tid)
    assert e["revision"] == 2 and e["status"] == "failed"
    assert checks["trace_receipt_match"]["status"] == "FAIL"
    (f,) = api.get("/findings")["items"]
    assert f["key"] == "tool_receipts" and f["trace_ids"] == [tid]


def test_receipts_behind_a_gap_in_the_chain_decide_nothing_until_it_closes(prod, worker):
    """Receipts that verify one by one, but come after a receipt the platform does not have, do
    not make the trace `authenticated`: the match waits for the chain. When the missing receipt
    arrives the chain is verified through them and the trace is checked again."""
    api = prod["api"]
    first = prod["chain"].call(_payload(prod["chain"], "f" * 32))
    assert prod["gw"].post("/tool-receipts", {"envelopes": [first]})["results"][0]["status"] == "accepted"
    missing = prod["chain"].call(_payload(prod["chain"], "e" * 32))  # signed, not sent yet
    tid = _production(prod)
    worker.drain()
    chain = api.get(f"/gateways/{prod['reg']['id']}")["chain"]
    assert chain["verified_seq"] == 1 and chain["max_seq"] == 5
    e, checks = _check(api, tid)
    m = checks["trace_receipt_match"]
    assert m["status"] == "INCONCLUSIVE" and "verified to seq 1" in m["reason"], m
    assert checks["tool_called"]["trust"] == "self_reported" and e["revision"] == 1

    assert prod["gw"].post("/tool-receipts", {"envelopes": [missing]})["results"][0]["status"] == "accepted"
    worker.drain()
    assert api.get(f"/gateways/{prod['reg']['id']}")["chain"]["verified_seq"] == 5
    e, checks = _check(api, tid)
    m = checks["trace_receipt_match"]
    assert e["revision"] == 2 and m["status"] == "PASS" and m["trust"] == "authenticated"
    assert checks["tool_called"]["trust"] == "authenticated"


def test_an_attestation_verifies_only_on_the_receipt_it_names(prod, worker):
    """The upstream signs the receipt id the gateway sent with the call and the digest of its
    answer: copied onto a receipt for another call with the same answer, it does not verify."""
    import base64
    import hashlib
    from uuid import uuid4

    api = prod["api"]
    up = rc.private_key_from_seed(bytes(range(32)))
    api.post(
        f"/gateways/{prod['reg']['id']}/upstream-keys",
        {"key_id": "cs-backend/1", "public_key": rc.public_key_b64(up), "tools": ["execute_refund"]},
    )
    digest = "sha256:" + hashlib.sha256(rc.jcs({"status": "completed"})).hexdigest()
    first = uuid4()
    att = {
        "key_id": "cs-backend/1",
        "sig": base64.b64encode(up.sign(rc.attestation_message(first, digest))).decode(),
    }

    def refund(amount, rid):
        p = {**_payload(prod["chain"], "d" * 32), "tool": "execute_refund", "enforced": True}
        p["args_digest"] = rc.args_digest({"order_id": "ORD-100", "amount": amount})
        p["upstream"] = {"status": 200, "result_digest": digest, "attestation": att}
        return prod["chain"].call(p, receipt_id=rid)

    out = prod["gw"].post("/tool-receipts", {"envelopes": [refund(100, first), refund(9000, uuid4())]})
    assert {x["status"] for x in out["results"]} == {"accepted"}, out
    stored = api.get(f"/gateways/{prod['reg']['id']}/receipts", params={"limit": 50})["items"]
    states = sorted((x["seq"], x.get("attestation")) for x in stored if x["tool"] == "execute_refund")
    assert [s for _, s in states] == ["verified", "bad_signature"]


def test_a_decided_match_the_receipts_no_longer_support_is_undecided_again(prod, worker):
    """A new closing receipt names a call whose receipt is still on its way: the PASS stored
    before no longer stands. A new revision says so, and the tool checks are the agent's word
    again until the receipts decide."""
    api = prod["api"]
    tid = _production(prod, calls=[CALLS[0]])
    worker.drain()
    e, checks = _check(api, tid)
    assert e["revision"] == 1 and checks["trace_receipt_match"]["status"] == "PASS"
    late = prod["chain"].close({"trace_id": tid}, calls=2)
    assert prod["gw"].post("/tool-receipts", {"envelopes": [late]})["results"][0]["status"] == "accepted"
    worker.drain()
    e, checks = _check(api, tid)
    m = checks["trace_receipt_match"]
    assert e["revision"] == 2 and m["status"] == "INCONCLUSIVE", m
    assert "names 2 call(s), 1 receipt(s) arrived" in m["reason"]
    assert checks["tool_called"]["trust"] == "self_reported"
    # the same state again stores nothing new
    again = prod["chain"].close({"trace_id": tid}, calls=2)
    prod["gw"].post("/tool-receipts", {"envelopes": [again]})
    worker.drain()
    assert _check(api, tid)[0]["revision"] == 2


def test_a_call_of_unknown_outcome_opens_a_finding_until_it_is_reconciled(prod, worker, monkeypatch):
    from agentrel_api.core.config import get_settings
    from agentrel_api.modules.gateways import health

    api, chain = prod["api"], prod["chain"]
    monkeypatch.setattr(get_settings(), "unknown_outcome_grace_s", 600)
    rid = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    unknown = {**_payload(chain, "c" * 32), "tool": "execute_refund", "upstream": {"unknown": True}}
    prod["gw"].post("/tool-receipts", {"envelopes": [chain.call(unknown, receipt_id=UUID(rid))]})
    worker.drain()
    health.sweep(now=datetime.now(UTC) + timedelta(seconds=300))
    assert _gateway_findings(api) == []  # the gateway is still looking it up
    health.sweep(now=datetime.now(UTC) + timedelta(seconds=601))
    (f,) = _gateway_findings(api)
    assert f["kind"] == "outcome_unknown" and f["severity"] == "high"
    detail = api.get(f"/findings/{f['id']}")
    assert [c["tool"] for c in detail["evidence"]["calls"]] == ["execute_refund"]
    assert detail["evidence"]["calls"][0]["receipt_id"] == rid

    decided = chain.reconcile(
        {
            "context": {"trace_id": "c" * 32},
            "tool": "execute_refund",
            "reconciles": rid,
            "outcome": "committed",
            "lookup": {"tool": "find_refund", "status": 200},
        }
    )
    prod["gw"].post("/tool-receipts", {"envelopes": [decided]})
    health.sweep(now=datetime.now(UTC) + timedelta(seconds=700))
    assert api.get(f"/findings/{f['id']}")["evidence"]["cleared_at"]


def test_a_call_the_tool_only_accepted_has_a_day(prod, worker, monkeypatch):
    from agentrel_api.core.config import get_settings
    from agentrel_api.modules.gateways import health

    api, chain = prod["api"], prod["chain"]
    monkeypatch.setattr(get_settings(), "unknown_outcome_grace_s", 600)
    ids = [f"aaaaaaaa-bbbb-4ccc-8ddd-00000000000{i}" for i in range(2)]
    for rid, upstream in zip(ids, ({"status": 202, "unknown": True}, {"unknown": True}), strict=True):
        body = {**_payload(chain, "c" * 32), "tool": "execute_refund", "upstream": upstream}
        prod["gw"].post("/tool-receipts", {"envelopes": [chain.call(body, receipt_id=UUID(rid))]})
    worker.drain()
    now = datetime.now(UTC)
    health.sweep(now=now + timedelta(seconds=700))
    (f,) = _gateway_findings(api)
    calls = api.get(f"/findings/{f['id']}")["evidence"]["calls"]
    assert [c["receipt_id"] for c in calls] == [ids[1]]  # the lost answer, and not yet the accepted call
    health.sweep(now=now + timedelta(seconds=86_500))
    ev = api.get(f"/findings/{f['id']}")["evidence"]
    assert [(c["receipt_id"], c.get("accepted", False)) for c in ev["calls"]] == [
        (ids[0], True),
        (ids[1], False),
    ]
    assert (ev["grace_s"], ev["accepted_grace_s"]) == (600, 86_400)


def test_a_refund_that_failed_after_it_was_accepted_was_not_made(prod, worker):
    """The monitor checks the trace again once it is signed what became of the work."""
    api, chain = prod["api"], prod["chain"]
    api.post(
        "/monitors",
        {
            "slug": "cs-refunds",
            "name": "Refunds are made",
            "agent": "customer-service",
            "assertions": [{"type": "tool_called", "tool": "execute_refund"}],
        },
    )
    rid = "aaaaaaaa-bbbb-4ccc-8ddd-000000000002"
    tid = _production(prod, unknown={"execute_refund": rid}, accepted=True)
    worker.drain()

    def checked():
        items = api.get("/online-evaluations", params={"trace_id": tid})["items"]
        (e,) = [x for x in items if x["monitor"]["slug"] == "cs-refunds"]
        return e["status"], {c["evaluator"]: c["status"] for c in e["checks"]}

    # until then nobody says that the refund was made, whatever the agent reports
    assert checked() == (
        "inconclusive",
        {"tool_called": "INCONCLUSIVE", "trace_receipt_match": "INCONCLUSIVE"},
    )
    decided = chain.reconcile(
        {
            "context": {"trace_id": tid},
            "tool": "execute_refund",
            "reconciles": rid,
            "outcome": "not_committed",
            "lookup": {"tool": "find_refund", "status": 200},
        }
    )
    prod["gw"].post("/tool-receipts", {"envelopes": [decided]})
    worker.drain()
    assert checked() == ("failed", {"tool_called": "FAIL", "trace_receipt_match": "PASS"})


def test_a_refund_the_system_of_record_shows_counts_as_made(prod, worker):
    """The gateway stopped mid-refund: the agent's span failed, the receipt was signed on restart
    as of unknown outcome, the session was never closed. When the gateway's reconcile receipt
    says the refund took effect, the monitor checks the trace again and `tool_called` passes on
    the gateway's word; the match itself stays undecided without a closing receipt."""
    api, chain = prod["api"], prod["chain"]
    api.post(
        "/monitors",
        {
            "slug": "cs-refunds",
            "name": "Refunds are made",
            "agent": "customer-service",
            "assertions": [{"type": "tool_called", "tool": "execute_refund"}],
        },
    )
    rid = "aaaaaaaa-bbbb-4ccc-8ddd-000000000001"
    tid = _production(
        prod,
        close=False,
        unknown={"execute_refund": rid},
        extra_attrs={"execute_refund": {"tool.status": "failed"}},
    )
    worker.drain()

    def refund_check():
        items = api.get("/online-evaluations", params={"trace_id": tid})["items"]
        (e,) = [x for x in items if x["monitor"]["slug"] == "cs-refunds"]
        return e, {c["evaluator"]: c for c in e["checks"]}

    e, checks = refund_check()
    assert checks["tool_called"]["status"] == "FAIL" and checks["tool_called"]["trust"] == "self_reported"
    assert checks["trace_receipt_match"]["status"] == "INCONCLUSIVE" and e["revision"] == 1

    decided = chain.reconcile(
        {
            "context": {"trace_id": tid},
            "tool": "execute_refund",
            "reconciles": rid,
            "outcome": "committed",
            "lookup": {"tool": "find_refund", "status": 200},
        }
    )
    prod["gw"].post("/tool-receipts", {"envelopes": [decided]})
    worker.drain()
    e, checks = refund_check()
    assert e["revision"] == 2 and e["status"] == "passed", checks
    called = checks["tool_called"]
    assert called["status"] == "PASS" and called["trust"] == "authenticated"
    assert (
        called["evidence"]["reconciled"] == "committed" and called["evidence"]["reported_status"] == "failed"
    )
    assert checks["trace_receipt_match"]["status"] == "INCONCLUSIVE"
    # the same receipt again: no new revision
    prod["gw"].post("/tool-receipts", {"envelopes": [decided]})
    worker.drain()
    assert refund_check()[0]["revision"] == 2


def test_a_finding_clears_only_on_a_verified_reconciliation_that_agrees(prod, worker, monkeypatch):
    """A reconcile receipt behind a gap in the chain does not clear the finding (the gap could
    hide one that disagrees); once the chain is verified through it, it does; a second one that
    disagrees opens it again."""
    from agentrel_api.core.config import get_settings
    from agentrel_api.modules.gateways import health

    api, chain = prod["api"], prod["chain"]
    monkeypatch.setattr(get_settings(), "unknown_outcome_grace_s", 600)
    rid = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    unknown = {**_payload(chain, "c" * 32), "tool": "execute_refund", "upstream": {"unknown": True}}
    prod["gw"].post("/tool-receipts", {"envelopes": [chain.call(unknown, receipt_id=UUID(rid))]})
    worker.drain()
    health.sweep(now=datetime.now(UTC) + timedelta(seconds=601))
    (f,) = [x for x in _gateway_findings(api) if x["kind"] == "outcome_unknown"]

    held = chain.call({**_payload(chain, "d" * 32), "tool": "lookup_order"})  # held back: a gap
    decided = chain.reconcile(
        {
            "context": {"trace_id": "c" * 32},
            "tool": "execute_refund",
            "reconciles": rid,
            "outcome": "committed",
            "lookup": {"tool": "find_refund", "status": 200},
        }
    )
    prod["gw"].post("/tool-receipts", {"envelopes": [decided]})
    health.sweep(now=datetime.now(UTC) + timedelta(seconds=700))
    cleared = api.get(f"/findings/{f['id']}")["evidence"].get("cleared_at")
    assert not cleared

    # the missing receipt arrives: the chain is verified through the reconcile receipt
    prod["gw"].post("/tool-receipts", {"envelopes": [held]})
    health.sweep(now=datetime.now(UTC) + timedelta(seconds=800))
    assert api.get(f"/findings/{f['id']}")["evidence"].get("cleared_at")

    # a second reconcile receipt that disagrees opens it again
    disagree = chain.reconcile(
        {
            "context": {"trace_id": "c" * 32},
            "tool": "execute_refund",
            "reconciles": rid,
            "outcome": "not_committed",
            "lookup": {"tool": "find_refund", "status": 200},
        }
    )
    prod["gw"].post("/tool-receipts", {"envelopes": [disagree]})
    health.sweep(now=datetime.now(UTC) + timedelta(seconds=900))
    open_ = [
        x
        for x in _gateway_findings(api)
        if x["kind"] == "outcome_unknown" and not x["evidence"].get("cleared_at")
    ]
    assert open_


# ------------------------------------------------------------------ copies of one gateway (ADR-0041)


@pytest.fixture
def copy(prod, client):
    key = Ed25519PrivateKey.generate()
    body = {
        "name": "cs-gateway-b",
        "agent": "customer-service",
        "copy_of": "cs-gateway",
        "keys": [{"key_id": "cs-gateway-b/1", "public_key": rc.public_key_b64(key), "custody": "file"}],
    }
    reg = prod["api"].post("/gateways", body)
    assert reg["copy_of"] == "cs-gateway"
    chain = rc.ReceiptChain("cs-gateway-b", "cs-gateway-b/1", key)
    return {**prod, "gw": api_for(client, reg["api_key"]), "reg": reg, "chain": chain, "key": key}


def test_a_trace_is_matched_to_the_copy_that_signed_it(prod, copy, worker):
    """The agent version declares `cs-gateway`; a session its copy served is in the copy's chain."""
    api = prod["api"]
    mine, others = _production(prod), _production(copy)
    worker.drain()
    for tid, name in ((mine, "cs-gateway"), (others, "cs-gateway-b")):
        e, checks = _check(api, tid)
        m = checks["trace_receipt_match"]
        assert e["status"] == "passed" and m["status"] == "PASS" and m["evidence"]["gateway"] == name
        assert checks["tool_called"]["trust"] == "authenticated"
    hidden = _production(copy, hide=("lookup_order",))  # a copy's receipts contradict a trace too
    worker.drain()
    _, checks = _check(api, hidden)
    assert checks["trace_receipt_match"]["status"] == "FAIL"


def test_a_session_that_went_through_two_copies_is_not_decided(prod, copy, worker):
    api = prod["api"]
    tid = _production(prod)
    stray = copy["chain"].call(_payload(copy["chain"], tid))  # signed for the trace, and in no span
    worker.drain()
    e, checks = _check(api, tid)
    assert checks["trace_receipt_match"]["status"] == "PASS"
    assert copy["gw"].post("/tool-receipts", {"envelopes": [stray]})["results"][0]["status"] == "accepted"
    worker.drain()
    e, checks = _check(api, tid)
    m = checks["trace_receipt_match"]
    assert e["revision"] == 2 and m["status"] == "FAIL"  # a call the agent left out is one, whoever signed it
    assert m["evidence"]["copies"] == ["cs-gateway", "cs-gateway-b"]


def test_a_receipt_of_the_other_copy_that_comes_late_takes_a_false_alarm_back(prod, copy, worker):
    """The same seq in both chains: the second check must not be taken for the first."""
    api = prod["api"]
    first = copy["chain"].call(_payload(copy["chain"], "f" * 32))
    assert copy["gw"].post("/tool-receipts", {"envelopes": [first]})["results"][0]["status"] == "accepted"
    late = []
    tid = _production(prod, elsewhere={"lookup_order": (copy["chain"], late)})
    (envelope,) = late
    worker.drain()
    e, checks = _check(api, tid)
    assert checks["trace_receipt_match"]["status"] == "FAIL"  # closed, and a span has no receipt
    assert copy["gw"].post("/tool-receipts", {"envelopes": [envelope]})["results"][0]["status"] == "accepted"
    worker.drain()
    e, checks = _check(api, tid)
    m = checks["trace_receipt_match"]
    assert e["revision"] == 2 and m["status"] == "INCONCLUSIVE" and "2 copies" in m["reason"], m
    assert checks["tool_called"]["trust"] == "self_reported"


def test_what_a_copy_may_be_registered_as(prod, copy):
    api = prod["api"]
    key = rc.public_key_b64(Ed25519PrivateKey.generate())
    body = {
        "name": "x",
        "agent": "customer-service",
        "keys": [{"key_id": "x/1", "public_key": key, "custody": "file"}],
    }
    for of, said in (("nobody", "has no gateway named"), ("cs-gateway-b", "is itself a copy")):
        with pytest.raises(ApiError, match=said) as refused:
            api.post("/gateways", {**body, "copy_of": of})
        assert refused.value.status == 422
    listed = {g["name"]: g["copy_of"] for g in api.get("/gateways")}
    assert listed == {"cs-gateway": None, "cs-gateway-b": "cs-gateway"}
