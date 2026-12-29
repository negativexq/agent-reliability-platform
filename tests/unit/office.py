"""An office agent behind the gateway: it sends mails, deletes files and exports contacts. No money in it."""

import inspect
import json
import re
from collections.abc import Callable
from typing import Any

import httpx
import yaml
from agentrel_gateway import ToolGateway, load_config
from agentrel_gateway.service import write_signing_key
from agentrel_guardrails import receipts as rc

AGENTS = {"writer": "writer-credential-0123456789", "cleaner": "cleaner-credential-0123456789"}
MAIL = {
    "type": "object",
    "required": ["to"],
    "additionalProperties": False,
    "properties": {"to": {}, "cc": {}, "bcc": {}, "text": {}, "key": {}},
}
POLICY: dict[str, Any] = {
    "id": "office",
    "tools": {
        "whoami": {"authentication": "none"},
        "send_mail": {"authentication": "none", "arguments": MAIL},
        "send_once": {"authentication": "none", "idempotency": {"key_arg": "key"}},
        "find_mail": {"authentication": "none"},
        "delete_file": {"authentication": "none"},
        "delete_folder": {"authentication": "none"},
        "export_contacts": {"authentication": "none"},
        "move": {"authentication": "none"},
    },
    "totals": {
        "mails": {
            "max": 10,
            "per": "day",
            "of": {"send_mail": {"entries": ["to", "cc", "bcc"]}, "send_once": {"entries": "to"}},
        },
        "deletions": {
            "max": 5,
            "per": "day",
            "of": {"delete_file": "calls", "delete_folder": {"sum": "files"}},
        },
        "moved": {"max": 20, "per": "hour", "of": {"move": {"sum": "items.quantity"}}},
        "exports": {"max": 100, "per": "week", "each": "person", "of": {"export_contacts": {"sum": "rows"}}},
    },
}


def observe(tool: str, args: dict[str, Any], payload: Any, session: Any) -> None:
    if tool == "whoami":
        session.principal, session.authenticated = {"person": payload["person"]}, True


class Office(httpx.AsyncBaseTransport):
    """Does what it is told and keeps count. `fails` decides what becomes of the next calls."""

    def __init__(self) -> None:
        self.done: list[tuple[str, dict[str, Any]]] = []
        self.fails: Callable[[str, dict[str, Any]], Any] = lambda *_: None

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        tool = request.url.path.rpartition("/")[2]
        if tool == "whoami":
            return httpx.Response(200, json={"person": dict(request.url.params)["person"]})
        if tool == "find_mail":
            key = dict(request.url.params).get("key")
            return httpx.Response(200, json={"mails": [a for t, a in self.done if a.get("key") == key]})
        args = json.loads(await request.aread())
        said: Any = self.fails(tool, args)
        if inspect.isawaitable(said):
            said = await said
        if isinstance(said, Exception):
            raise said
        if said is not None:
            return said
        self.done.append((tool, args))
        return httpx.Response(200, json={"state": "done"})

    def count(self, tool: str) -> int:
        return sum(t == tool for t, _ in self.done)


def office(folder, monkeypatch, policy: dict[str, Any] | None = None, **config) -> tuple[ToolGateway, Office]:
    for name, token in AGENTS.items():
        monkeypatch.setenv(f"OFFICE_{name.upper()}", token)
    folder.mkdir(exist_ok=True)
    if not (folder / "key").exists():
        write_signing_key(folder / "key")
    (folder / "policy.yaml").write_text(yaml.safe_dump(policy or POLICY, sort_keys=False))
    tools: dict[str, Any] = {
        t: {"upstream": "office", "method": "POST", "path": f"/{t}", "body": "arguments"}
        for t in (policy or POLICY)["tools"]
    }
    tools["whoami"] = {"upstream": "office", "path": "/whoami", "query": {"person": "person"}}
    tools["find_mail"] = {"upstream": "office", "path": "/find_mail", "query": {"key": "key"}}
    if "send_once" in tools:
        tools["send_once"]["reconcile"] = {
            "tool": "find_mail",
            "args": {"key": "key"},
            "found": "mails",
            "settle_s": 0,
        }
    raw = {
        "gateway_id": "office-gw",
        "agent": "office",
        "agents": [
            {
                "token": f"env:OFFICE_{n.upper()}",
                "credential_id": n,
                "version_id": "00000000-0000-0000-0000-000000000001",
                "artifact_digest": "sha256:" + "0" * 64,
            }
            for n in AGENTS
        ],
        "policy": "policy.yaml",
        "signing": {"key_id": "office-gw/1", "key_file": "key"},
        "spool_dir": "spool",
        "observer": "tests.unit.office:observe",
        "upstreams": {"office": {"url": "http://office"}},
        "tools": tools,
        **config,
    }
    (folder / "gateway.yaml").write_text(yaml.safe_dump(raw))
    upstream = Office()
    return ToolGateway(load_config(folder / "gateway.yaml"), upstream_transport=upstream), upstream


async def ask(gw: ToolGateway, session: str, tool: str, who: str = "writer", **args: Any) -> str:
    """ "ok", the rule that refused the call, or the status."""
    h = {"Authorization": f"Bearer {AGENTS[who]}", "X-Session-Id": session}
    a = await gw.call(tool, args, h)
    if a.status == 200:
        return "ok"
    err = json.loads(a.body).get("error", {}) if a.status in (403, 503) else {}
    return err.get("rule") or err.get("code") or str(a.status)


def last_receipt(gw: ToolGateway) -> dict[str, Any]:
    public = gw.chain.key.public_key()
    found = [r for r in gw.spool.pending(10_000)[0] if r.kind == "receipt"]
    return dict(rc.open_envelope(found[-1].envelope, {"office-gw/1": public}).payload)


def on_disk(folder) -> str:
    return "\n".join(p.read_text(errors="replace") for p in folder.rglob("totals/*.json"))


def names_in(text: str) -> list[str]:
    return re.findall(r"[a-z]+@[a-z.]+", text)
