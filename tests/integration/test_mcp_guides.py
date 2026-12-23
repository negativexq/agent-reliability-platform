"""What makes the MCP server usable without its documentation: parameters that explain themselves, the
skills and the guide, and the tools that close the loop from a finding to a tested release (ADR-0044)."""

import hashlib
import json
import re

import pytest
import yaml
from agentrel_api.modules.mcp import skills
from agentrel_guardrails import receipts
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.conftest import ADMIN
from tests.integration.test_mcp import call, evaluated, recorded, tool  # noqa: F401
from tests.integration.test_scoped_keys import SCENARIO, _http, _key

pytestmark = pytest.mark.integration
READ, WRITE = "/api/v1/mcp", "/api/v1/mcp/write"
MODERN = "2026-07-28"


@pytest.fixture(autouse=True)
def _fresh_rate_limit():
    from agentrel_api.modules.mcp.server import limits

    limits.hits.clear()


def modern(client, method, params=None, path=READ, key=ADMIN):
    """A request of the revision the skills extension is written for: no handshake before it."""
    meta = {
        "io.modelcontextprotocol/protocolVersion": MODERN,
        "io.modelcontextprotocol/clientCapabilities": {"extensions": {"io.modelcontextprotocol/skills": {}}},
        "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
    }
    headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": MODERN,
        "Mcp-Method": method,
        "Authorization": f"Bearer {key}",
    }
    if params and "uri" in params:
        headers["Mcp-Name"] = params["uri"]
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": {**(params or {}), "_meta": meta}}
    return client.post(path, headers=headers, json=body).json()


def test_every_tool_and_every_parameter_says_what_it_is(client):
    tools = call(client, "tools/list", path=WRITE).json()["result"]["tools"]
    assert len(tools) == 34
    for t in tools:
        assert t["title"] and len(t["description"]) > 30, t["name"]
        assert t["annotations"]["readOnlyHint"] in (True, False)
        for name, schema in t["inputSchema"]["properties"].items():
            assert len(schema.get("description", "")) > 10, f"{t['name']}.{name}"
    read = {t["name"] for t in call(client, "tools/list").json()["result"]["tools"]}
    # only what is marked as a change is left out of the read endpoint, and all of it
    assert read == {t["name"] for t in tools if t["annotations"]["readOnlyHint"]}


def test_the_skills_are_served_as_the_extension_says(client):
    caps = modern(client, "server/discover")["result"]["capabilities"]
    assert "io.modelcontextprotocol/skills" in caps["extensions"] and "resources" in caps
    listed = modern(client, "skills/list")["result"]
    assert listed["resultType"] == "complete" and listed["ttlMs"] > 0 and listed["cacheScope"] == "public"
    assert [s["frontmatter"]["name"] for s in listed["skills"]] == list(skills.NAMES)
    for s in listed["skills"]:
        assert modern(client, "skills/get", {"uri": s["uri"]})["result"]["skill"] == s
        assert s["uri"].split("/")[-2:] == [s["frontmatter"]["name"], "SKILL.md"]
        [content] = modern(client, "resources/read", {"uri": s["uri"]})["result"]["contents"]
        raw = content["text"].encode()
        assert content["mimeType"] == "text/markdown"
        [file] = s["resources"]
        assert file == {
            "uri": s["uri"],
            "digest": "sha256:" + hashlib.sha256(raw).hexdigest(),
            "size": len(raw),
        }
        assert yaml.safe_load(content["text"].split("---\n")[1]) == s["frontmatter"]
    error = modern(client, "skills/get", {"uri": "skill://agentreliability/none/SKILL.md"})["error"]
    assert error["code"] == -32602


def test_the_guide_gives_the_same_texts_to_a_client_without_skills(client, api):
    key = _key(api, use="mcp:read")
    _, overview = tool(client, "guide", key=key)
    for s in skills.ALL:
        assert s.name in overview and s.description in overview
        err, text = tool(client, "guide", key=key, topic=s.name)
        # ours, so it is not marked as text nobody should follow
        assert not err and text == s.body and "agent-data" not in text
    assert tool(client, "guide", topic="something else")[0]


def test_the_skills_name_only_tools_there_are(client, api):
    """A tool that is renamed must not leave a skill behind that sends a model looking for it."""
    tools = call(client, "tools/list", path=WRITE).json()["result"]["tools"]
    names = {t["name"] for t in tools}
    parameters = {p for t in tools for p in t["inputSchema"]["properties"]}
    evaluators = {e["name"] for e in api.get("/evaluators")}
    known = names | parameters | evaluators
    known |= {"latest_trace_id", "fixture_examples", "recorded_tool_results", "errors", "valid"}
    known |= {"sample_trace_ids", "required_suites", "request_template", "response_mapping"}
    for s in skills.ALL:
        said = {w for w in re.findall(r"`([a-z]+(?:_[a-z]+)+)`", s.text)}
        assert said <= known, (s.name, said - known)
        assert said & names
        assert len(s.text.splitlines()) < 200 and len(s.description) < 1024


def test_the_scenario_in_the_skill_can_be_saved(client, api):
    [example] = re.findall(r"```yaml\n(.*?)```", skills.get("write-scenario").text, re.S)
    err, text = tool(client, "validate_scenario", yaml=example)
    assert not err and recorded(text)["valid"] is True, text


def test_a_test_goes_into_a_suite_and_nothing_comes_out_of_it(client, api):
    api.post("/agents", {"slug": "scoped", "name": "s", "risk_level": "low", "agent_type": "rag"})
    key = _key(api, use="mcp:write")

    def write(name, **args):
        return tool(client, name, key=key, path=WRITE, **args)

    for slug in ("one", "two"):
        assert not write("save_scenario", yaml=SCENARIO.format(slug=slug))[0]
    err, text = write("add_to_suite", suite="mine", scenarios=["one"])
    assert err and "new_suite_name" in text and api.get("/test-suites") == []
    made = recorded(write("add_to_suite", suite="mine", scenarios=["one"], new_suite_name="Mine")[1])
    assert made["created"] and made["scenarios"] == ["one"]
    more = recorded(write("add_to_suite", suite="mine", scenarios=["two"])[1])
    assert not more["created"] and more["scenarios"] == ["one", "two"]
    assert write("add_to_suite", suite="mine", scenarios=["nope"])[0]

    [suite] = recorded(tool(client, "get_suite", key=key)[1])
    assert suite["slug"] == "mine" and suite["scenarios"] == 2 and suite["approval"] is None
    whole = recorded(tool(client, "get_suite", key=key, suite="mine")[1])
    assert [s["slug"] for s in whole["scenarios"]] == ["one", "two"]
    saved = recorded(tool(client, "get_scenario", key=key, scenario="two")[1])
    assert saved["version"] == 1 and yaml.safe_load(saved["yaml"])["id"] == "two"

    # the route that can take scenarios out does not know an MCP key, also not from a tool
    from agentrel_api.core.auth import VIA_MCP
    from agentrel_api.main import app
    from fastapi.testclient import TestClient

    async def as_a_tool(scope, receive, send):
        await app({**scope, VIA_MCP: True}, receive, send)

    path = f"/test-suites/{api.get('/test-suites')[0]['id']}/scenarios"
    marked = TestClient(as_a_tool)
    assert _http(marked, key, "POST", path, json={"scenario_slugs": ["one"]}).status_code == 200
    assert _http(marked, key, "PUT", path, json={"scenario_slugs": ["one"]}).status_code == 403
    assert _http(client, key, "POST", path, json={"scenario_slugs": ["one"]}).status_code == 403
    assert len(api.get("/test-suites")[0]["scenarios"]) == 2


def test_a_reader_cannot_change_a_suite(client, api, capsys):
    assert "Unknown tool" in tool(client, "add_to_suite", suite="x", scenarios=["y"])[1]
    from agentrel_api.seed import create_key

    create_key("only-looks@demo.test", "viewer")
    viewer = re.search(r"ar_\S+", capsys.readouterr().out).group(0)
    err, text = tool(
        client, "add_to_suite", key=viewer, path=WRITE, suite="x", scenarios=[], new_suite_name="X"
    )
    assert err and "not allowed" in text and api.get("/test-suites") == []


def test_the_gate_is_previewed_and_nothing_is_decided(client, api, evaluated):  # noqa: F811
    key = _key(api, use="mcp:read")
    api.post(f"/releases/{evaluated['release']}/evaluate")
    [release] = recorded(tool(client, "list_releases", key=key, agent="customer-service")[1])["releases"]
    assert release["id"] == evaluated["release"] and release["decision"] == "BLOCK"
    assert recorded(tool(client, "list_releases", key=key, decision="PASS")[1])["releases"] == []

    runs = recorded(tool(client, "list_runs", key=key, agent="customer-service", limit=2)[1])
    assert runs["total"] == 3 and runs["next_cursor"] and len(runs["runs"]) == 2
    rest = recorded(
        tool(client, "list_runs", key=key, agent="customer-service", limit=2, cursor=runs["next_cursor"])[1]
    )
    assert {r["id"] for r in runs["runs"] + rest["runs"]} == {evaluated[k] for k in ("v1", "v2", "v2b")}

    slug = release["policy"]["slug"]
    both = [evaluated["v2"], evaluated["v2b"]]
    seen = recorded(
        tool(client, "preview_gate", key=key, policy=slug, runs=both, baseline_run=evaluated["v1"])[1]
    )
    gate = recorded(tool(client, "explain_gate", key=key, release=release["id"])[1])
    # the same rules, the same reasons as the decision that was made
    assert seen["preview"] is True and seen["decision"] == gate["decision"] == "BLOCK"
    names = [r["rule"] for r in gate["rules_not_passed"]]
    assert names and [r["rule"] for r in seen["rules_not_passed"]] == names
    good = recorded(tool(client, "preview_gate", key=key, policy=slug, runs=[evaluated["v1"]])[1])
    assert "approval_bypasses" not in [r["rule"] for r in good["rules_not_passed"]]
    assert len(api.get("/releases")) == 1
    assert tool(client, "preview_gate", key=key, policy="none", runs=both)[0]


@pytest.fixture
def gateway(api):
    api.post("/agents", {"slug": "pay", "name": "Pay", "risk_level": "high", "agent_type": "rag"})
    sign = Ed25519PrivateKey.generate()
    keys = [{"key_id": "gw/1", "public_key": receipts.public_key_b64(sign), "custody": "file"}]
    made = api.post("/gateways", {"name": "gw-pay", "agent": "pay", "keys": keys})
    chain = receipts.ReceiptChain("gw-pay", "gw/1", sign)
    envelopes = [
        chain.call(
            {
                "mode": "enforce",
                "act": {"agent_id": "pay", "credential_id": "c"},
                "context": {"session_id": f"s-{i}"},
                "tool": "refund",
                "args_digest": "sha256:" + "0" * 64,
                "args_preview": {"amount": i},
                "policy_digest": "sha256:" + "0" * 64,
                "decision": "BLOCK" if i % 10 == 0 else "ALLOW",
                "reason": "over the limit" if i % 10 == 0 else "",
                "upstream": {} if i % 10 == 0 else {"status": 200},
                "enforced": True,
            }
        )
        for i in range(1, 61)
    ]
    return made, [*envelopes, chain.checkpoint()]


def test_what_a_gateway_signed_is_read_newest_first(client, api, gateway):
    made, envelopes = gateway
    key = _key(api, use="mcp:read")
    [g] = recorded(tool(client, "get_gateway", key=key)[1])
    assert g["name"] == "gw-pay" and g["agent"] == "pay" and g["health"] == "not_started"
    assert recorded(tool(client, "list_receipts", key=key, gateway="gw-pay")[1])["receipts"] == []

    r = _http(client, made["api_key"], "POST", "/tool-receipts", json={"envelopes": envelopes})
    assert r.status_code == 200, r.text
    one = recorded(tool(client, "get_gateway", key=key, gateway="gw-pay")[1])
    assert one["health"] == "ok" and one["verified_seq"] == 60 and one["chain"]["gaps"] == []
    # neither key of the gateway is of any use to who asks
    assert made["api_key"] not in json.dumps(one) and "public_key" not in json.dumps(one)

    seqs, before = [], None
    while True:
        args = {"before_seq": before} if before else {}
        page = recorded(tool(client, "list_receipts", key=key, gateway="gw-pay", limit=25, **args)[1])
        seqs += [x["seq"] for x in page["receipts"]]
        before = page["next_before_seq"]
        if not before:
            break
    assert seqs == list(range(60, 0, -1))

    args = {"gateway": "gw-pay", "decision": "BLOCK", "limit": 4}
    first = recorded(tool(client, "list_receipts", key=key, **args)[1])
    assert [x["seq"] for x in first["receipts"]] == [60, 50, 40, 30]
    assert first["receipts"][0]["reason"] == "over the limit" and "upstream" not in first["receipts"][0]
    assert first["receipts"][0]["arguments"] == {"amount": 60}
    then = recorded(tool(client, "list_receipts", key=key, before_seq=first["next_before_seq"], **args)[1])
    assert [x["seq"] for x in then["receipts"]] == [20, 10] and then["next_before_seq"] is None
    # receipts next to each other: none is lost where one page ends
    allowed, before = [], None
    while True:
        args = {"before_seq": before} if before else {}
        text = tool(client, "list_receipts", key=key, gateway="gw-pay", decision="ALLOW", limit=7, **args)[1]
        page = recorded(text)
        allowed += [x["seq"] for x in page["receipts"]]
        before = page["next_before_seq"]
        if not before:
            break
    assert allowed == [n for n in range(60, 0, -1) if n % 10]
    err, text = tool(client, "list_receipts", key=key, gateway="none")
    assert err and "get_gateway" in text


def test_a_long_conversation_comes_in_parts(client, api, monkeypatch):
    from agentrel_api.modules.mcp import tools

    turns = [{"trace_id": f"{i:032x}", "input": "x" * 900, "output": "y" * 900} for i in range(90)]

    async def get(self, path, **params):
        return {"session_id": "long", "turns": turns}

    monkeypatch.setattr(tools.Platform, "get", get)
    seen, after = [], 0
    while True:
        _, text = tool(client, "get_session", session_id="long", after_turn=after)
        assert len(text.encode()) <= tools.REPLY_BUDGET
        part = recorded(text)
        seen += [t["trace_id"] for t in part["turns"]]
        after = part.get("next_after_turn")
        if not after:
            break
    assert seen == [t["trace_id"] for t in turns]
