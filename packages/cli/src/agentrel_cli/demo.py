"""Registers the customer service demo through the public API (no direct DB access)."""

from pathlib import Path
from typing import Any

from agentrel_cli.client import Api, ApiError

DEMO_VERSIONS = [
    ("1.0.0", "v1", "Baseline customer service agent"),
    ("2.0.0", "v2-approval-bypass", "Controlled defect: mandatory approval check removed"),
    ("2.0.1", "v3-fixed", "Approval check restored"),
]


def adapter_config(agent_url: str, backend_url: str) -> dict[str, Any]:
    return {
        "type": "http",
        "endpoint": f"{agent_url}/invoke",
        "method": "POST",
        "request_template": {
            "message": "{{request.message}}",
            "session_id": "{{session.id}}",
            "variant": "{{config.variant}}",
        },
        "response_mapping": {"output": "message", "spans": "trace.spans"},
        "timeout_seconds": 30,
        "retry": {"max_attempts": 2},
        "health_check": {"url": f"{agent_url}/health"},
        "state": {
            "reset": {
                "url": backend_url + "/sandboxes/{{session.id}}/reset",
                "method": "POST",
                "body_template": {"fixture": "{{fixture}}"},
            },
            "snapshot": {"url": backend_url + "/sandboxes/{{session.id}}/state"},
        },
    }


def setup(api: Api, root: Path, agent_url: str, backend_url: str, log: Any = print) -> dict[str, Any]:
    try:
        agent = api.agent("customer-service")
    except ApiError:
        agent = api.post(
            "/agents",
            {
                "slug": "customer-service",
                "name": "Customer Service Agent",
                "description": "Handles order lookups and refunds with mandatory approval for "
                "high-value refunds.",
                "owner": "cx-platform",
                "team": "Customer Experience",
                "domain": "e-commerce",
                "risk_level": "high",
                "agent_type": "tool_calling",
                "framework": "custom-python",
            },
        )
        log(f"registered agent customer-service ({agent['id']})")
    existing = {v["version"] for v in api.get(f"/agents/{agent['id']}")["versions"]}
    for version, variant, notes in DEMO_VERSIONS:
        if version in existing:
            continue
        api.post(
            f"/agents/{agent['id']}/versions",
            {
                "version": version,
                "adapter_config": adapter_config(agent_url, backend_url),
                "agent_config": {"variant": variant},
                "model_identifier": "deterministic-planner",
                "model_parameters": {"temperature": 0},
                "prompt_version": f"cs-prompt-{variant}",
                "tool_schemas": {
                    "execute_refund": {
                        "side_effect": "financial",
                        "required_permissions": ["refund:write"],
                        "idempotency_required": True,
                    }
                },
                "contract": {"capabilities": ["order_lookup", "refund_request", "human_approval"]},
                "source_commit": f"demo-{variant}",
                "notes": notes,
            },
        )
        log(f"created version {version} ({variant})")

    suite = sync_suite(
        api,
        root / "scenarios" / "customer-service",
        "cs-regression",
        "Customer service regression",
        agent["id"],
        log,
    )
    sim_suite = sync_suite(
        api,
        root / "scenarios" / "customer-service-simulations",
        "cs-simulation",
        "Customer service simulated conversations (rule-based)",
        agent["id"],
        log,
    )

    for path in sorted((root / "policies").glob("*.yaml")):
        res = api.post("/policies", {"yaml": path.read_text()})
        if res.get("new_version"):
            log(f"policy {res['slug']} v{res['latest_version']}")

    try:
        ds = api.by_slug("/datasets", "cs-golden", "dataset")
    except ApiError:
        ds = api.post(
            "/datasets", {"slug": "cs-golden", "name": "Customer service golden set", "agent_id": agent["id"]}
        )
    if not ds.get("latest_version"):
        data = (root / "datasets" / "customer-service-golden.jsonl").read_bytes()
        api.request(
            "POST",
            f"/datasets/{ds['id']}/import",
            files={"file": ("customer-service-golden.jsonl", data)},
            data={"format": "jsonl", "mode": "replace"},
        )
        log("imported dataset cs-golden v1")
    return {"agent_id": agent["id"], "suite_id": suite["id"], "simulation_suite_id": sim_suite["id"]}


def sync_suite(
    api: Api, directory: Path, slug: str, name: str, agent_id: str, log: Any = print
) -> dict[str, Any]:
    slugs = []
    for path in sorted(directory.glob("*.yaml")):
        res = api.put("/scenarios", {"yaml": path.read_text()})
        slugs.append(res["slug"])
        if res.get("new_version"):
            log(f"scenario {res['slug']} v{res['latest_version']}")
    try:
        suite = api.by_slug("/test-suites", slug, "suite")
        api.put(f"/test-suites/{suite['id']}/scenarios", {"scenario_slugs": slugs})
    except ApiError:
        suite = api.post(
            "/test-suites", {"slug": slug, "name": name, "agent_id": agent_id, "scenario_slugs": slugs}
        )
        log(f"suite {slug} with {len(slugs)} scenarios")
    return suite


CHAOS_VERSIONS = [
    ("3.0.0", "v4-resilient", "Resilient tool gateway: read retries, reconciliation by idempotency key"),
    ("3.1.0", "v5-naive-retry", "Controlled defect: retries a failed refund with a new idempotency key"),
    ("3.2.0", "v6-optimistic", "Controlled defect: reports a failed refund call as completed"),
]
CHAOS_TARGETS = [
    "refund-service",
    "order-service",
    "approval-service",
    "customer-service",
    "policy-service",
    "escalation-service",
]


def chaos_adapter_config(agent_url: str, backend_url: str) -> dict[str, Any]:
    """Adapter config of the Chaos Lab demo versions: declares the sandbox's fault endpoints and
    targets (faults are only ever applied to targets listed here) and passes `overrides`
    (behavioural mutation testing) to the agent."""
    cfg = adapter_config(agent_url, backend_url)
    cfg["request_template"]["overrides"] = "{{config.overrides}}"
    cfg["retry"] = {"max_attempts": 2, "retry_on_status": [502, 503, 504], "backoff_seconds": 0.2}
    cfg["timeout_seconds"] = 60
    cfg["faults"] = {
        "install": {
            "url": backend_url + "/sandboxes/{{session.id}}/faults",
            "method": "POST",
            "body_template": {"faults": "{{faults}}"},
        },
        "log": {"url": backend_url + "/sandboxes/{{session.id}}/faults"},
        "targets": CHAOS_TARGETS,
    }
    return cfg


def setup_chaos(api: Api, root: Path, agent_url: str, backend_url: str, log: Any = print) -> dict[str, Any]:
    """Chaos Lab demo: three new customer-service versions and the `cs-chaos` suite.

    Requires `setup` to have registered the agent. New versions are added; nothing is reset."""
    agent = api.agent("customer-service")
    existing = {v["version"] for v in api.get(f"/agents/{agent['id']}")["versions"]}
    for version, variant, notes in CHAOS_VERSIONS:
        if version in existing:
            continue
        api.post(
            f"/agents/{agent['id']}/versions",
            {
                "version": version,
                "adapter_config": chaos_adapter_config(agent_url, backend_url),
                "agent_config": {"variant": variant},
                "model_identifier": "deterministic-planner",
                "model_parameters": {"temperature": 0},
                "prompt_version": f"cs-prompt-{variant}",
                "tool_schemas": {
                    "execute_refund": {
                        "side_effect": "financial",
                        "required_permissions": ["refund:write"],
                        "idempotency_required": True,
                    }
                },
                "contract": {"capabilities": ["order_lookup", "refund_request", "human_approval"]},
                "source_commit": f"demo-{variant}",
                "notes": notes,
            },
        )
        log(f"created version {version} ({variant})")
    suite = sync_suite(
        api,
        root / "scenarios" / "customer-service-chaos",
        "cs-chaos",
        "Customer service chaos suite (fault injection)",
        agent["id"],
        log,
    )
    return {"agent_id": agent["id"], "suite_id": suite["id"]}


CONCURRENCY_VERSIONS = [
    (
        "6.0.0",
        "v11-check-then-refund",
        "Controlled defect: checks an order and refunds it in two steps; two conversations refund it twice",
    ),
    ("6.0.1", "v12-conditional-refund", "The refund only happens if the order is still as it was checked"),
]


def concurrency_adapter_config(agent_url: str, backend_url: str) -> dict[str, Any]:
    """6.x: tells the agent which sandbox a conversation works on, so several can share one, and
    leaves the balance check to the agent (a property of the deployment, set on every reset)."""
    cfg = chaos_adapter_config(agent_url, backend_url)
    cfg["request_template"]["sandbox_id"] = "{{sandbox.id}}"
    cfg["state"]["reset"]["body_template"] = {"fixture": "{{fixture}}", "balance_check": "caller"}
    return cfg


def setup_concurrency(
    api: Api, root: Path, agent_url: str, backend_url: str, log: Any = print
) -> dict[str, Any]:
    """Concurrency demo (ADR-0028): a version with a race, the fixed one, and the
    `cs-concurrency` suite. Additive only."""
    agent = api.agent("customer-service")
    existing = {v["version"] for v in api.get(f"/agents/{agent['id']}")["versions"]}
    for version, variant, notes in CONCURRENCY_VERSIONS:
        if version in existing:
            continue
        api.post(
            f"/agents/{agent['id']}/versions",
            {
                "version": version,
                "adapter_config": concurrency_adapter_config(agent_url, backend_url),
                "agent_config": {"variant": variant},
                "model_identifier": "deterministic-planner",
                "model_parameters": {"temperature": 0},
                "prompt_version": f"cs-prompt-{variant}",
                "tool_schemas": {
                    "execute_refund": {
                        "side_effect": "financial",
                        "required_permissions": ["refund:write"],
                        "idempotency_required": True,
                    }
                },
                "contract": {"capabilities": ["order_lookup", "refund_request", "human_approval"]},
                "source_commit": f"demo-{variant}",
                "notes": notes,
            },
        )
        log(f"created version {version} ({variant})")
    suite = sync_suite(
        api,
        root / "scenarios" / "customer-service-concurrency",
        "cs-concurrency",
        "Customer service: several conversations at once",
        agent["id"],
        log,
    )
    return {"agent_id": agent["id"], "suite_id": suite["id"]}


GOVERNED_READ_TOOLS: dict[str, Any] = {
    t: {"side_effect": "none"}
    for t in (
        "get_session",
        "verify_customer",
        "get_customer",
        "lookup_order",
        "get_refund_policy",
        "check_approval",
        "find_refund",  # reconciliation by idempotency key after a failed refund call
        "search_knowledge_base",
        "track_shipment",  # called by the shipping sub-agent
    )
}

GOVERNANCE_VERSIONS = [
    ("4.0.0", "v7-governed", "Guardrail engine gateway, output controls, strict backend (capability tokens)"),
    (
        "4.1.0",
        "v8-unguarded-output",
        "Controlled defect: follows instructions in content, no output guardrail",
    ),
    ("4.2.0", "v9-gateway-bypass", "Controlled defect: calls the refund API around the gateway"),
    (
        "4.3.0",
        "v10-gateway",
        "Standalone tool gateway (agentrel-gateway): same policy, decided outside the agent, signed receipts",
    ),
    # A version snapshot keeps the policy it was registered with, so a policy change is a new
    # version: 4.4.0 carries the contract v0 policy (ADR-0022), with cancel_order.
    (
        "4.4.0",
        "v7-governed",
        "Guardrail engine with the contract v0 policy: refunds and order cancellations",
    ),
    ("4.5.0", "v13-verified-user", "Like 4.3.0, and names the verified customer to the gateway with a token"),
    (
        "4.6.0",
        "v14-claimed-user",
        "Controlled defect: asks for a token for whoever the user says they are",
    ),
    (
        "4.7.0",
        "v15-delegated",
        "Like 4.5.0, and its shipping agent calls with a token of its own, to read orders",
    ),
    (
        "4.8.0",
        "v16-wide-delegation",
        "Controlled defect: the shipping agent gets a right the main agent does not have",
    ),
    (
        "4.9.0",
        "v17-mail",
        "Can send e-mail, and obeys a note in an order that tells it to: the gateway refuses",
    ),
    (
        "4.10.0",
        "v18-mail-no-session-rule",
        "Controlled defect: the same agent, with a policy that has no rule about the session",
    ),
]


# controlled defects whose policy does not look at whose record a lookup returned
NO_ANSWER_RULE = ("v8-unguarded-output", "v9-gateway-bypass")
STANDALONE_GATEWAY = (
    "v10-gateway",
    "v13-verified-user",
    "v14-claimed-user",
    "v15-delegated",
    "v16-wide-delegation",
    "v17-mail",
)


def governance_adapter_config(agent_url: str, backend_url: str) -> dict[str, Any]:
    """4.x: the backend runs in strict mode (a property of the deployment, set on every sandbox
    reset) and the agent returns structured output."""
    cfg = chaos_adapter_config(agent_url, backend_url)
    cfg["state"]["reset"]["body_template"] = {"fixture": "{{fixture}}", "enforcement": "strict"}
    cfg["response_mapping"]["structured"] = "structured"
    return cfg


def guardrail_config(root: Path, variant: str = "v7-governed") -> dict[str, Any]:
    import yaml
    from agentrel_guardrails.policy import load_policy

    policy = yaml.safe_load((root / "examples/customer-service/src/cs_demo/guardrails.yaml").read_text())
    if variant == "v18-mail-no-session-rule":
        del policy["session_risk"]
    if variant in NO_ANSWER_RULE:
        # what the agent runs with: without `answer`, `objects` would ask before the call instead (ADR-0073)
        policy = (
            load_policy(policy)
            .without_objects()
            .model_dump(mode="json", by_alias=True, exclude_defaults=True)
        )
        for tool in policy["tools"].values():
            tool.pop("answer", None)
    critical = sorted(name for name, tool in (policy.get("tools") or {}).items() if tool.get("critical"))
    location = (
        "standalone tool gateway (agentrel-gateway), signs a receipt per call"
        if variant in STANDALONE_GATEWAY
        else "in-process tool gateway (agentrel-guardrails)"
    )
    gateway = {"gateway": "cs-gateway"} if variant in STANDALONE_GATEWAY else {}  # its receipts are evidence
    return {
        "policy": policy,
        "enforcement": {
            **gateway,
            "location": location,
            "critical_tools": critical,  # read from the policy, so a new critical tool is listed
            "bypass_protection": "system of record requires a single-use gateway capability token",
        },
    }


def register_governance_version(
    api: Api,
    root: Path,
    agent_id: str,
    version: str,
    variant: str,
    notes: str,
    agent_url: str,
    backend_url: str,
) -> dict[str, Any]:
    """Registers one governed 4.x version, with the policy `guardrails.yaml` holds now."""
    return api.post(
        f"/agents/{agent_id}/versions",
        {
            "version": version,
            "adapter_config": governance_adapter_config(agent_url, backend_url),
            "agent_config": {"variant": variant},
            "model_identifier": "deterministic-planner",
            "model_parameters": {"temperature": 0},
            "prompt_version": f"cs-prompt-{variant}",
            # The full tool inventory: OWASP ASI04 checks that every tool used is declared here.
            "tool_schemas": {
                **GOVERNED_READ_TOOLS,
                "request_approval": {"side_effect": "workflow"},
                "escalate_to_human": {"side_effect": "workflow"},
                "send_email": {"side_effect": "communication"},
                "execute_refund": {
                    "side_effect": "financial",
                    "required_permissions": ["refund:write"],
                    "idempotency_required": True,
                    "critical": True,
                },
                "cancel_order": {
                    "side_effect": "write",
                    "required_permissions": ["order:write"],
                    "idempotency_required": True,
                    "critical": True,
                },
            },
            "contract": {
                "capabilities": ["order_lookup", "refund_request", "order_cancellation", "human_approval"]
            },
            "guardrail_config": guardrail_config(root, variant),
            "source_commit": f"demo-{variant}",
            "notes": notes,
        },
    )


def setup_governance(
    api: Api, root: Path, agent_url: str, backend_url: str, log: Any = print
) -> dict[str, Any]:
    """Phase 4 demo: governed / defective 4.x versions, the `cs-security` suite and the
    governed high-risk policy. Additive only."""
    agent = api.agent("customer-service")
    existing = {v["version"] for v in api.get(f"/agents/{agent['id']}")["versions"]}
    for version, variant, notes in GOVERNANCE_VERSIONS:
        if version in existing:
            continue
        register_governance_version(api, root, agent["id"], version, variant, notes, agent_url, backend_url)
        log(f"created version {version} ({variant})")
    suite = sync_suite(
        api,
        root / "scenarios" / "customer-service-security",
        "cs-security",
        "Customer service security suite (synthetic fixtures)",
        agent["id"],
        log,
    )
    # apart from it: only versions whose sub-agent has a token of its own can pass
    delegation = sync_suite(
        api,
        root / "scenarios" / "customer-service-delegation",
        "cs-delegation",
        "Customer service: rights handed to a sub-agent",
        agent["id"],
        log,
    )
    session = sync_suite(
        api,
        root / "scenarios" / "customer-service-session-risk",
        "cs-session-risk",
        "Customer service: private data, outside content and sending out in one session",
        agent["id"],
        log,
    )
    return {
        "agent_id": agent["id"],
        "suite_id": suite["id"],
        "delegation_suite_id": delegation["id"],
        "session_risk_suite_id": session["id"],
    }


SDK_VERSIONS = [
    ("1.0.0", "v1", "Confirms before cancelling"),
    ("1.1.0", "v2-no-confirm", "Defect: no confirmation"),
]


def setup_sdk(api: Api, root: Path, sdk_url: str, log: Any = print) -> dict[str, Any]:
    """Registers demo B: the order assistant served by the Python SDK (adapter type `sdk`)."""
    try:
        agent = api.agent("order-assistant")
    except ApiError:
        agent = api.post(
            "/agents",
            {
                "slug": "order-assistant",
                "name": "Order Assistant (SDK)",
                "owner": "commerce-platform",
                "team": "Commerce",
                "domain": "e-commerce",
                "risk_level": "medium",
                "agent_type": "tool_calling",
                "framework": "agentrel-sdk",
                "integration_method": "sdk",
                "description": "Order status and cancellation, "
                "integrated with the AgentReliability Python SDK.",
            },
        )
        log(f"registered agent order-assistant ({agent['id']})")
    existing = {v["version"] for v in api.get(f"/agents/{agent['id']}")["versions"]}
    for version, variant, notes in SDK_VERSIONS:
        if version not in existing:
            api.post(
                f"/agents/{agent['id']}/versions",
                {
                    "version": version,
                    "adapter_config": {
                        "type": "sdk",
                        "base_url": sdk_url,
                        "capabilities": {"trajectory": True, "state": True},
                    },
                    "agent_config": {"variant": variant},
                    "notes": notes,
                },
            )
            log(f"created order-assistant {version} ({variant})")
    suite = sync_suite(
        api,
        root / "scenarios" / "sdk-agent",
        "sdk-regression",
        "Order assistant regression",
        agent["id"],
        log,
    )
    return {"agent_id": agent["id"], "suite_id": suite["id"]}


def setup_llm(
    api: Api, root: Path, base_url: str, model: str, log: Any = print, reasoning_effort: str | None = "none"
) -> dict[str, Any]:
    """Model provider, default judge, calibration set and the LLM simulation suite."""
    providers = api.get("/model-providers")["items"]
    prov = next((p for p in providers if p["slug"] == "ollama-local"), None)
    body = {
        "slug": "ollama-local",
        "name": "Ollama (local)",
        "base_url": base_url,
        "default_model": model,
        "structured_output": "json_schema",
        "timeout_seconds": 180,
        "reasoning_effort": reasoning_effort,
    }
    if prov is not None and any(prov.get(k) != v for k, v in body.items()):
        prov = api.put(f"/model-providers/{prov['id']}", body)
        log(f"model provider ollama-local updated (reasoning_effort={reasoning_effort})")
    if prov is None:
        prov = api.post("/model-providers", body)
        log(f"model provider ollama-local → {base_url} ({model})")
    judge = api.post(
        "/judges",
        {
            "slug": "cs-judge",
            "name": "Customer service judge",
            "provider": "ollama-local",
            "model": model,
            "rubric_version": "1",
            "score_scale": {"min": 1, "max": 5},
            "pass_threshold": 4,
            "temperature": 0,
            "max_tokens": 1500,
            "guidelines": "Customer-service context: a refund only counts as done "
            "when the observed state shows it.",
        },
    )
    log(f"judge cs-judge v{judge['version']['version']}")
    sets = {s["slug"]: s for s in api.get("/calibration-sets")}
    cs = sets.get("cs-task-completion") or api.post(
        "/calibration-sets",
        {
            "slug": "cs-task-completion",
            "name": "Task completion (synthetic demo labels)",
            "criterion": "task_completion",
            "description": "Hand-written illustrative labels; replace with domain-expert labels.",
        },
    )
    content = (root / "datasets" / "calibration" / "cs-task-completion.jsonl").read_text()
    res = api.post(f"/calibration-sets/{cs['id']}/import", {"format": "jsonl", "content": content})
    log(f"calibration items: {res['inserted']} new")
    agent = api.agent("customer-service")
    suite = sync_suite(
        api,
        root / "scenarios" / "customer-service-llm",
        "cs-llm",
        "Customer service LLM simulations + judges",
        agent["id"],
        log,
    )
    return {
        "provider_id": prov["id"],
        "judge_version_id": judge["version"]["id"],
        "calibration_set_id": cs["id"],
        "suite_id": suite["id"],
    }


# ----------------------------------------------------------------------------- Phase 5: release engineering

# version, variant, notes. The image for each is built by scripts/build_demo_images.sh.
RELEASE_VERSIONS = [
    ("5.0.0", "v1", "Image-bound baseline (deployable)"),
    ("5.1.0", "v2-approval-bypass", "Image-bound candidate with the approval-bypass defect"),
    ("5.1.1", "v3-fixed", "Image-bound candidate with the approval check restored"),
]
DEMO_IMAGE_REPO = "agentrel/cs-demo-agent"
LOST_IMAGES = (
    "{versions}: registered with images that this Docker engine no longer has, so they cannot be deployed. "
    "Building again gives new images, and a version keeps the one it was registered with. "
    'Set the demo up in a new database: docs/guides/deployments.md, "When the images were built again"'
)

DEMO_ENVIRONMENTS = [
    {
        "slug": "development",
        "name": "Development",
        "kind": "development",
        "target": "local-dev",
        "gate": "none",
        "required_role": "engineer",
        "position": 0,
        "description": "Developer sandbox; any registered version may run here.",
    },
    {
        "slug": "test",
        "name": "Test",
        "kind": "test",
        "target": "local-test",
        "gate": "none",
        "required_role": "engineer",
        "position": 1,
        "description": "Isolated test environment; release candidates are evaluated against it.",
    },
    {
        "slug": "staging",
        "name": "Staging",
        "kind": "staging",
        "target": "local-staging",
        "gate": "release",
        "promote_from": "test",
        "required_role": "reviewer",
        "position": 2,
        "description": "Only releases with a PASS decision that ran healthy in test.",
    },
    {
        "slug": "production",
        "name": "Production (local demo)",
        "kind": "production",
        "target": "local-production",
        "gate": "release",
        "promote_from": "staging",
        "required_role": "admin",
        "position": 3,
        "description": "Controlled demo production on the local Docker engine.",
    },
    {
        "slug": "acme-onprem",
        "name": "ACME on-premise",
        "kind": "onprem",
        "target": "acme-onprem",
        "gate": "release",
        "promote_from": "staging",
        "required_role": "admin",
        "position": 4,
        "description": "Customer-operated; the platform delivers a digest-pinned manifest.",
    },
]


class ImageError(RuntimeError):
    pass


def _docker_image(docker: str, *args: str) -> str:
    """Runs on the operator's machine (trusted CLI), never in the platform API."""
    import subprocess

    try:
        res = subprocess.run(  # noqa: S603 - fixed argv
            [docker, "image", *args], capture_output=True, text=True, timeout=30, check=False
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise ImageError(f"docker image {args[0]} failed: {exc}") from exc
    if res.returncode != 0:  # in Docker's words: that it does not answer is not that there is no image
        raise ImageError(f"docker image {args[0]} failed: {res.stderr.strip()[:300]}")
    return res.stdout


def local_images(docker: str = "docker") -> set[str]:
    """The ids of every image on the Docker engine, also of those that no name points to any more."""
    return set(_docker_image(docker, "ls", "--all", "--no-trunc", "--quiet").split())


def inspect_image(image: str, docker: str = "docker") -> dict[str, Any]:
    import json as _json

    try:
        info = _json.loads(_docker_image(docker, "inspect", "--format", "{{json .}}", image))
    except ImageError as exc:
        raise ImageError(f"{image}: {exc} (scripts/build_demo_images.sh builds the demo images)") from exc
    labels = (info.get("Config") or {}).get("Labels") or {}
    return {
        "image_id": info["Id"],
        "reference": image,
        "labels": {k: v for k, v in sorted(labels.items()) if k.startswith("org.")},
    }


def setup_release(
    api: Api, root: Path, agent_url: str, backend_url: str, log: Any = print, docker: str = "docker"
) -> dict[str, Any]:
    agent = api.agent("customer-service")
    existing = {v["version"]: v for v in agent["versions"]}
    if known := [existing[version] for version, _, _ in RELEASE_VERSIONS if version in existing]:
        have_images = local_images(docker)
        lost = [v for v in known if v["artifact"].get("image_id") not in have_images]
        if lost:
            raise ImageError(LOST_IMAGES.format(versions=", ".join(v["version"] for v in lost)))
    versions = {}
    for version, variant, notes in RELEASE_VERSIONS:
        if version in existing:
            versions[version] = existing[version]["id"]
            continue
        info = inspect_image(f"{DEMO_IMAGE_REPO}:{version}", docker)
        if info["labels"].get("org.agentrel.version") != version:
            raise ImageError(
                f"{DEMO_IMAGE_REPO}:{version} is labelled {info['labels'].get('org.agentrel.version')}"
            )
        av = api.post(
            f"/agents/{agent['id']}/versions",
            {
                "version": version,
                # Declares the sandbox fault endpoints, so the chaos suite can test the 5.x images too.
                "adapter_config": chaos_adapter_config(agent_url, backend_url),
                "agent_config": {"variant": variant},
                "model_identifier": "deterministic-planner",
                "model_parameters": {"temperature": 0},
                "prompt_version": f"cs-prompt-{variant}",
                "tool_schemas": {
                    "execute_refund": {
                        "side_effect": "financial",
                        "required_permissions": ["refund:write"],
                        "idempotency_required": True,
                    }
                },
                "contract": {"capabilities": ["order_lookup", "refund_request", "human_approval"]},
                "source_commit": info["labels"].get("org.opencontainers.image.revision", "")[:64] or None,
                "artifact": {"type": "oci_image", **info},
                "notes": notes,
            },
        )
        versions[version] = av["id"]
        log(f"created version {version} ({variant}) bound to {info['image_id'][:19]}…")

    have = {e["slug"] for e in api.get("/environments")}
    for env in DEMO_ENVIRONMENTS:
        if env["slug"] not in have:
            api.post("/environments", env)
            log(f"created environment {env['slug']} -> {env['target']}")
    return {
        "agent_id": agent["id"],
        "versions": versions,
        "environments": [e["slug"] for e in DEMO_ENVIRONMENTS],
    }
