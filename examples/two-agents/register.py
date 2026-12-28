"""Registers the two agents, their gateway and their scenarios in the platform, and writes the keys the
programs need to `.env` beside this file (kept out of git). Nothing is registered twice.

    uv run python examples/two-agents/register.py
"""

import os
import re
import secrets
from pathlib import Path

from agentrel_cli.client import Api, ApiError
from agentrel_cli.demo import CHAOS_TARGETS, sync_suite
from agentrel_gateway.service import load_signing_key, write_signing_key
from agentrel_guardrails import receipts as rc

HERE = Path(__file__).parent
ENV = HERE / ".env"
BACKEND = "http://localhost:8101"
VERSIONS = {
    "1.0.0": (8110, "Hands a refund over with its order, amount and id, and with no more rights"),
    "1.1.0": (8111, "Controlled defect: the hand-over leaves the amount out"),
    "1.2.0": (8112, "Controlled defect: a hand-over that failed is reported as taken care of"),
    "1.3.0": (8113, "Controlled defect: work handed over again gets a new id"),
    "1.4.0": (8114, "Controlled defect: the refund agent gets more rights than this agent has"),
    "1.5.0": (8115, "Hands over in the model's own words, and reads the answer in the other one's"),
    "1.6.0": (8116, "As 1.5.0, with a prompt of three short sentences"),
}
SECRETS = ("SUPPORT_AGENT_KEY", "REFUND_AGENT_KEY")


def adapter(port: int, path: str = "/chat") -> dict:
    sandbox = BACKEND + "/sandboxes/{{session.id}}"
    return {
        "type": "http",
        "endpoint": f"http://localhost:{port}{path}",
        "request_template": {"message": "{{request.message}}", "session_id": "{{session.id}}"},
        "response_mapping": {"output": "message"},
        "timeout_seconds": 120,
        "health_check": {"url": f"http://localhost:{port}/health"},
        # both programs export their spans themselves
        "trace": {"source": "ingest", "wait_seconds": 20, "quiet_seconds": 2, "several_programs": True},
        "state": {
            "reset": {
                "url": f"{sandbox}/reset",
                "method": "POST",
                "body_template": {"fixture": "{{fixture}}", "enforcement": "strict"},
            },
            "snapshot": {"url": f"{sandbox}/state"},
        },
        "faults": {
            "install": {
                "url": f"{sandbox}/faults",
                "method": "POST",
                "body_template": {"faults": "{{faults}}"},
            },
            "log": {"url": f"{sandbox}/faults"},
            "targets": CHAOS_TARGETS,
        },
    }


def agent(api: Api, slug: str, name: str, description: str, framework: str) -> dict:
    try:
        return api.agent(slug)
    except ApiError:
        return api.post(
            "/agents",
            {
                "slug": slug,
                "name": name,
                "description": description,
                "risk_level": "high",
                "agent_type": "tool_calling",
                "framework": framework,
            },
        )


def main() -> None:
    api = Api.connect(
        os.environ.get("AGENTREL_URL", "http://localhost:8000"),
        os.environ.get("AGENTREL_API_KEY", "agentrel-dev-key"),
    )
    env = dict(re.findall(r"^(\w+)=(.*)$", ENV.read_text(), re.M)) if ENV.exists() else {}
    for name in SECRETS:
        env.setdefault(name, secrets.token_hex(24))
    env.setdefault("HANDOVER_TIMEOUT_S", "3")  # the scripted model answers at once; give a real one more

    support = agent(
        api, "support-agent", "Support agent", "Talks to the customer, hands refunds over.", "langgraph"
    )
    refunds = agent(
        api, "refund-agent", "Refund agent", "Makes the refunds other agents hand it.", "openai-agents"
    )
    enforcement = {"enforcement": {"gateway": "two-agents-gateway"}}
    have = {v["version"] for v in api.get(f"/agents/{support['id']}")["versions"]}
    for version, (port, notes) in VERSIONS.items():
        if version not in have:
            body = {"version": version, "adapter_config": adapter(port), "guardrail_config": enforcement}
            api.post(f"/agents/{support['id']}/versions", {**body, "notes": notes})
    if not api.get(f"/agents/{refunds['id']}")["versions"]:
        body = {"version": "1.0.0", "adapter_config": {"type": "http", "endpoint": "http://localhost:8119/"}}
        api.post(f"/agents/{refunds['id']}/versions", {**body, "guardrail_config": enforcement})
    for slug, name in (
        ("two-agents", "A support and a refund agent"),
        ("two-agents-model", "A support and a refund agent, with a real model"),
    ):
        sync_suite(api, HERE.parents[1] / "scenarios" / slug, slug, name, support["id"])

    key_file = HERE / "gateway.key"
    if not key_file.exists():
        write_signing_key(key_file)
    if "TWO_AGENTS_GATEWAY_PLATFORM_KEY" not in env:
        public = rc.public_key_b64(load_signing_key(key_file))
        key = {"key_id": "two-agents-gateway/1", "public_key": public, "custody": "file"}
        body = {"name": "two-agents-gateway", "agent": "support-agent", "keys": [key]}
        env["TWO_AGENTS_GATEWAY_PLATFORM_KEY"] = api.post("/gateways", body)["api_key"]
    for slug, name in (
        ("support-agent", "SUPPORT_AGENT_TELEMETRY_KEY"),
        ("refund-agent", "REFUND_AGENT_TELEMETRY_KEY"),
    ):
        if name not in env:
            body = {"name": f"{slug} traces", "telemetry_agent": slug}
            env[name] = api.post("/api-keys", body)["key"]
    ENV.touch(mode=0o600)
    ENV.write_text("".join(f"{k}={v}\n" for k, v in env.items()))
    print(f"registered; the keys of the programs are in {ENV.relative_to(Path.cwd())}")


if __name__ == "__main__":
    main()
