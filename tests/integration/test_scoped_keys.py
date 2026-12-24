"""Keys that hold less than their member (core/auth.py): MCP and CI keys, and keys that end."""

from datetime import timedelta

import pytest
from agentrel_api.core.config import get_settings
from agentrel_api.core.db import session_scope, utcnow
from agentrel_api.modules.identity.models import ApiKey
from agentrel_api.modules.mcp.server import limits
from sqlalchemy import update

from tests.conftest import ADMIN
from tests.integration.test_mcp import call, recorded, tool

pytestmark = pytest.mark.integration
WRITE = "/api/v1/mcp/write"
SCENARIO = """
id: {slug}
name: {slug}
agent: scoped
steps: [{{user: hello}}]
assertions: [{{type: output_contains, text: hi}}]
"""


@pytest.fixture(autouse=True)
def _agent(api):
    limits.hits.clear()
    api.post("/agents", {"slug": "scoped", "name": "s", "risk_level": "low", "agent_type": "rag"})


def _key(api, **kw):
    return api.post("/api-keys", {"name": "k", **kw})["key"]


def _http(client, key, method, path, **kw):
    return client.request(method, f"/api/v1{path}", headers={"Authorization": f"Bearer {key}"}, **kw)


def test_an_mcp_key_works_over_mcp_and_nowhere_else(client, api):
    key = _key(api, use="mcp:read")
    err, text = tool(client, "whoami", key=key)
    assert not err and recorded(text)["role"] == "viewer"  # the member is an admin
    assert not tool(client, "validate_scenario", key=key, yaml=SCENARIO.format(slug="x"))[0]
    # the write endpoint refuses it, and so does every REST route, also for reading
    r = call(client, "tools/list", key=key, path=WRITE)
    assert r.status_code == 403 and "reads only" in r.text
    for method, path in (("GET", "/agents"), ("GET", "/me"), ("GET", "/traces"), ("POST", "/api-keys")):
        r = _http(client, key, method, path, json={"name": "x"} if method == "POST" else None)
        assert r.status_code == 403, path
    # a client cannot claim to be the MCP server
    for name in ("agentrel.via_mcp", "X-Agentrel-Via-Mcp", "agentrel-via-mcp"):
        h = {"Authorization": f"Bearer {key}", name: "true"}
        assert client.get("/api/v1/agents", headers=h).status_code == 403


def test_the_write_tools_change_what_they_are_for_and_the_audit_log_says_how(client, api):
    key = _key(api, use="mcp:write")
    err, text = tool(client, "save_scenario", key=key, path=WRITE, yaml=SCENARIO.format(slug="via-mcp"))
    assert not err, text
    events = api.get("/audit-events", params={"limit": 50})
    rows = events["items"] if isinstance(events, dict) else events
    saved = next(e for e in rows if e["action"] == "scenario_version.create")
    assert saved["data"]["via"] == "mcp"
    # inside the same process, with the same mark: still nothing but the tools' own routes
    from agentrel_api.modules.mcp import platform as p

    async def inside():
        async with p.client() as c:
            h = {"Authorization": f"Bearer {key}"}
            return [
                (await c.request(m, f"/api/v1{path}", headers=h, json={})).status_code
                for m, path in (
                    ("POST", "/auth/sessions/revoke-others"),
                    ("POST", "/releases/00000000-0000-0000-0000-000000000000/reviews"),
                    ("POST", "/approvals/00000000-0000-0000-0000-000000000000/decide"),
                    ("POST", "/api-keys"),
                    ("POST", "/policies"),
                    ("POST", "/deployments"),
                )
            ]

    import anyio

    assert anyio.run(inside) == [403] * 6


def test_a_tool_cannot_be_led_to_another_route(client, api):
    for bad in ("../auth/sessions/revoke-others?", "../agents?", "x/../../me", "%2e%2e%2fagents"):
        err, text = tool(client, "acknowledge_finding", path=WRITE, finding_id=bad)
        assert err and "not an id" in text, text
        assert tool(client, "get_finding", finding_id=bad)[0]


def test_a_ci_key_is_an_engineer_that_signs_nothing(client, api):
    key = _key(api, use="ci")
    assert _http(client, key, "GET", "/me").json()["role"] == "engineer"
    r = _http(client, key, "PUT", "/scenarios", json={"yaml": SCENARIO.format(slug="from-ci")})
    assert r.status_code == 200, r.text
    zero = "00000000-0000-0000-0000-000000000000"
    for method, path, body in (
        ("POST", f"/releases/{zero}/reviews", {"verdict": "approve", "comment": "c"}),
        ("POST", f"/approvals/{zero}/decide", {"decision": "approve"}),
        ("POST", f"/annotation-tasks/{zero}/annotations", {"verdict": "pass"}),
        ("POST", "/api-keys", {"name": "more"}),
        ("DELETE", f"/api-keys/{zero}", None),
        ("POST", "/auth/session", None),
        ("POST", "/auth/sessions/revoke-others", None),
    ):
        r = _http(client, key, method, path, json=body)
        assert r.status_code == 403, (path, r.text)


ZERO = "00000000-0000-0000-0000-000000000000"
SIGNED_FOR = [  # method, path, body: what a person signs for, and what decides who can
    ("POST", f"/releases/{ZERO}/reviews", {"verdict": "approve", "comment": "c"}),
    ("POST", f"/releases/{ZERO}/withdraw", {"reason": "because"}),
    ("POST", f"/approvals/{ZERO}/decide", {"decision": "approve"}),
    ("POST", f"/annotation-tasks/{ZERO}/annotations", {"verdict": "pass"}),
    ("POST", f"/annotation-tasks/{ZERO}/adjudicate", {"verdict": "pass"}),
    ("POST", f"/policy-versions/{ZERO}/approval", {}),
    ("POST", "/auth/session", None),
    ("POST", "/api-keys", {"name": "more", "use": "full"}),
    ("DELETE", f"/api-keys/{ZERO}", None),
    ("POST", "/members/invites", {"email": "mine@demo.test", "name": "me", "role": "admin"}),
    ("POST", "/members/reviewer@agentrel.local/password-link", None),
    ("PATCH", "/members/reviewer@agentrel.local", {"role": "admin"}),
    ("DELETE", "/members/reviewer@agentrel.local", None),
    ("POST", "/gateways", {"name": "mine", "agent": "scoped", "keys": []}),
    ("POST", f"/gateways/{ZERO}/keys", {}),
    ("POST", f"/gateways/{ZERO}/api-keys", None),
    ("PATCH", "/environments/production", {"require_approved_tests": False}),
]


def test_a_key_cannot_sign_unless_it_was_made_to(client, api):
    """The key of an admin, as it is made when nobody chose anything (ADR-0043)."""
    made = api.post("/api-keys", {"name": "script"})
    key = made["key"]
    assert (made["use"], made["full"]) == ("api", False)
    me = _http(client, key, "GET", "/me").json()
    assert (me["role"], me["use"]) == ("admin", "api")
    # the work of its member's role
    r = _http(client, key, "PUT", "/scenarios", json={"yaml": SCENARIO.format(slug="by-script")})
    assert r.status_code == 200, r.text
    assert _http(client, key, "GET", "/alert-channels").status_code == 200
    assert not tool(client, "save_scenario", key=key, path=WRITE, yaml=SCENARIO.format(slug="s2"))[0]
    for method, path, body in SIGNED_FOR:
        r = _http(client, key, method, path, json=body)
        assert r.status_code == 403 and "person signs for" in r.text, (path, r.text)
    # one that can has to be asked for
    full = api.post("/api-keys", {"name": "mine", "use": "full"})
    assert (full["use"], full["full"]) == (None, True)
    for method, path, body in SIGNED_FOR[:3]:
        assert _http(client, full["key"], method, path, json=body).status_code != 403, path
    shown = {k["name"]: k["full"] for k in api.get("/api-keys")}
    assert shown["mine"] and shown["bootstrap-admin"] and not shown["script"]


def test_an_admin_cannot_make_a_key_that_signs_for_somebody_else(client, api):
    body = {"name": "k", "email": "reviewer@agentrel.local"}
    r = _http(client, ADMIN, "POST", "/api-keys", json={**body, "use": "full"})
    assert r.status_code == 403 and "only they" in r.text
    assert api.post("/api-keys", body)["use"] == "api"


def test_every_change_a_reviewer_or_admin_makes_says_whether_a_key_may(client):
    """A new route of this kind fails here until somebody has decided: `person=True`, or this list."""
    from agentrel_api.main import app

    def guards(dependant):
        for d in dependant.dependencies:
            names = getattr(d.call, "__code__", None)
            if names and names.co_freevars and "person" in names.co_freevars:
                yield dict(zip(names.co_freevars, (c.cell_contents for c in d.call.__closure__), strict=True))
            yield from guards(d)

    open_to_keys, signed = set(), set()
    routes = [
        r for one in app.routes for r in getattr(getattr(one, "original_router", None), "routes", [one])
    ]
    for route in routes:
        for g in guards(route.dependant) if hasattr(route, "dependant") else ():
            if route.methods & {"POST", "PUT", "PATCH", "DELETE"} and g["minimum"] in ("reviewer", "admin"):
                (signed if g["person"] else open_to_keys).add(route.path.removeprefix("/api/v1"))
    assert len(signed) >= 15
    first = {"/" + path.split("/")[1] for path in open_to_keys}
    assert first == {
        "/agents",
        "/alert-channels",
        "/alert-deliveries",
        "/alert-rules",
        "/findings",
        "/incidents",
        "/model-prices",
        "/model-providers",
        "/traces",
        "/workspace",
    }


def test_a_read_only_key_reads_and_changes_nothing(client, api):
    """Every route of the API is tried, so one that is added later is too."""
    import re

    from agentrel_api.main import app

    key = _key(api, use="read", expires_in_days=90)
    me = _http(client, key, "GET", "/me").json()
    assert me["role"] == "viewer" and me["use"] == "read"  # the member is an admin
    for path in ("/agents", "/traces", "/monitors", "/findings", "/releases", "/environments", "/overview"):
        assert _http(client, key, "GET", path).status_code == 200, path

    tried, open_ = 0, []
    before = api.get("/audit-events?limit=1")["items"][0]["id"]
    for path, ops in app.openapi()["paths"].items():
        url = re.sub(r"\{[^}]+\}", "00000000-0000-0000-0000-000000000000", path).removeprefix("/api/v1")
        for method in {m.upper() for m in ops} - {"GET", "HEAD", "OPTIONS"}:
            r = _http(client, key, method, url, json={})
            tried += 1
            if r.status_code != 403:
                open_.append((method, url, r.status_code))
    assert tried > 80
    # these take no key: they ask for a password, or for a link an admin sent
    links = {"/auth/access-links/inspect", "/auth/access-links/accept"}
    assert {u for _, u, _ in open_} == {"/auth/sign-in", *links}, open_
    assert api.get("/audit-events?limit=1")["items"][0]["id"] == before


def test_a_read_only_key_over_mcp_has_the_read_tools(client, api):
    key = _key(api, use="read")
    assert not tool(client, "whoami", key=key)[0]
    assert not tool(client, "validate_scenario", key=key, yaml=SCENARIO.format(slug="x"))[0]
    r = call(client, "tools/list", key=key, path=WRITE)
    assert r.status_code == 403 and "reads only" in r.text


def test_a_key_is_never_more_than_its_member(client, api, capsys):
    from agentrel_api.seed import create_key

    create_key("only-looks@demo.test", "viewer")
    viewer = capsys.readouterr().out.strip().splitlines()[-1]
    for use in ("mcp:write", "ci"):
        assert _http(client, viewer, "POST", "/api-keys", json={"name": "k", "use": use}).status_code == 403
    r = _http(client, viewer, "POST", "/api-keys", json={"name": "k", "use": "mcp:read"})
    assert r.status_code == 201 and r.json()["use"] == "mcp:read"
    r = _http(client, viewer, "POST", "/api-keys", json={"name": "k", "use": "read"})
    assert r.status_code == 201 and r.json()["use"] == "read"
    r = client.post(
        "/api/v1/api-keys",
        headers={"Authorization": f"Bearer {ADMIN}"},
        json={"name": "k", "use": "ci", "telemetry_agent": "scoped"},
    )
    assert r.status_code == 422 and "one use" in r.text


def test_a_key_ends_and_so_does_the_session_it_opened(client, api):
    made = api.post("/api-keys", {"name": "short", "use": "full", "expires_in_days": 30})
    key, h = made["key"], {"Authorization": f"Bearer {made['key']}"}
    assert made["expires_at"] and _http(client, key, "GET", "/agents").status_code == 200
    assert client.post("/api/v1/auth/session", headers=h).status_code == 200
    assert client.get("/api/v1/agents").status_code == 200  # with the cookie
    with session_scope() as db:
        db.execute(
            update(ApiKey).where(ApiKey.id == made["id"]).values(expires_at=utcnow() - timedelta(seconds=1))
        )
    r = _http(client, key, "GET", "/agents")
    assert r.status_code == 401 and "expired" in r.text
    assert client.get("/api/v1/agents").status_code == 401
    client.cookies.clear()
    r = call(client, "tools/list", key=key)
    assert r.status_code == 401 and "expired" in r.text


def test_the_mcp_limit_counts_the_key_and_forgets_made_up_ones(client, api, monkeypatch):
    monkeypatch.setattr(get_settings(), "mcp_requests_per_minute", 2)

    def ask(header):
        h = {"Accept": "application/json, text/event-stream", "Authorization": header}
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        return client.post("/api/v1/mcp", headers=h, json=body).status_code

    said = [ask(f"{word}{ADMIN}") for word in ("Bearer ", "bearer ", "BEARER ", "Bearer   ")]
    assert said == [200, 200, 429, 429]
    limits.hits.clear()
    assert {ask(f"Bearer made-up-{i}") for i in range(20)} == {401} and not limits.hits


def test_hidden_text_reaches_a_coding_agent_in_the_open(client, api):
    api.post(
        "/agents", {"slug": "hid", "name": "Shop\u200b\U000e0049", "risk_level": "low", "agent_type": "rag"}
    )
    _, text = tool(client, "list_agents")
    assert "\U000e0049" not in text and "\u200b" not in text and "Shop\\u200b" in text


def test_the_audit_log_names_the_key_a_change_was_made_with(client, api):
    listed = {k["name"]: k["id"] for k in api.get("/api-keys")}
    ci = _key(api, use="ci")
    ci_id = next(k["id"] for k in api.get("/api-keys") if k["id"] not in listed.values())
    yaml = "id: from-ci\nrisk_level: low\nquality: {task_success_rate: {min: 0.1}}\n"
    assert _http(client, ci, "POST", "/policies", json={"yaml": yaml}).status_code == 201
    api.post("/policies", {"yaml": yaml.replace("0.1", "0.9")})
    by_person, by_ci = api.get("/audit-events", params={"resource_type": "policy"})["items"][:2]
    assert by_ci["data"]["via"] == "ci" and by_ci["data"]["api_key_id"] == ci_id
    assert by_ci["api_key"] and by_ci["actor"] == by_person["actor"]  # the member it belongs to
    assert "via" not in by_person["data"] and by_person["data"]["api_key_id"] in listed.values()
