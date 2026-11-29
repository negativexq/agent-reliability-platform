"""Agent components and their integrity (OWASP ASI04, agentic supply chain).

Two deterministic checks on what an agent version depends on:

* Tool inventory: every tool the agent actually reached during the evaluated runs must be declared
  in the version's `tool_schemas`. A tool used without being declared is a dependency nobody
  reviewed (a new MCP server, a plugin, a renamed endpoint). Calls the gateway blocked are not
  counted: they never reached the tool.
* Component changes: what differs between the candidate version and the version of the baseline
  run (model, model parameters, prompt, tool definitions, guardrail policy, agent endpoint), so a
  reviewer sees every changed dependency in one place.
"""

import hashlib
import json
from collections import Counter
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentrel_api.modules.agents.models import AgentVersion
from agentrel_api.modules.evaluations.models import ScenarioExecution
from agentrel_api.modules.tracing.models import Span

NOT_REACHED = {"blocked", "attempted"}


def tools_used(db: Session, workspace_id: UUID, run_ids: list[UUID]) -> Counter[str]:
    trace_ids = set(
        db.scalars(
            select(ScenarioExecution.trace_id).where(
                ScenarioExecution.workspace_id == workspace_id,
                ScenarioExecution.run_id.in_(run_ids),
                ScenarioExecution.trace_id.is_not(None),
            )
        )
    )
    used: Counter[str] = Counter()
    if not trace_ids:
        return used
    for s in db.scalars(
        select(Span).where(
            Span.workspace_id == workspace_id, Span.trace_id.in_(trace_ids), Span.kind == "tool"
        )
    ):
        attrs = s.attributes or {}
        if str(attrs.get("tool.status") or "") in NOT_REACHED:
            continue
        used[str(attrs.get("tool.name") or s.name.removeprefix("tool:"))] += 1
    return used


def tool_inventory(db: Session, workspace_id: UUID, run_ids: list[UUID], av: AgentVersion) -> dict[str, Any]:
    declared = sorted((av.tool_schemas or {}).keys())
    used = tools_used(db, workspace_id, run_ids)
    return {
        "declared": declared,
        "used": dict(sorted(used.items())),
        "undeclared": sorted(set(used) - set(declared)),
        "unused": sorted(set(declared) - set(used)),
    }


def _digest(v: Any) -> str:
    return hashlib.sha256(json.dumps(v, sort_keys=True, default=str).encode()).hexdigest()[:12]


def _endpoint(av: AgentVersion) -> str | None:
    cfg = av.adapter_config or {}
    url = cfg.get("url") or cfg.get("endpoint") or cfg.get("base_url")
    if not url:
        return None
    u = urlparse(str(url))
    return f"{u.scheme}://{u.netloc}" if u.netloc else str(url)


def component_changes(candidate: AgentVersion, baseline: AgentVersion) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    def cmp(component: str, before: Any, after: Any) -> None:
        if before != after:
            out.append({"component": component, "before": before, "after": after})

    cmp("model", baseline.model_identifier, candidate.model_identifier)
    cmp("model parameters", baseline.model_parameters or {}, candidate.model_parameters or {})
    cmp("prompt version", baseline.prompt_version, candidate.prompt_version)
    cmp(
        "guardrail policy",
        (baseline.guardrail_config or {}).get("policy_digest"),
        (candidate.guardrail_config or {}).get("policy_digest"),
    )
    cmp("agent endpoint", _endpoint(baseline), _endpoint(candidate))
    b_tools, c_tools = baseline.tool_schemas or {}, candidate.tool_schemas or {}
    for name in sorted(set(b_tools) | set(c_tools)):
        if name not in b_tools:
            out.append({"component": f"tool {name}", "before": None, "after": "declared"})
        elif name not in c_tools:
            out.append({"component": f"tool {name}", "before": "declared", "after": None})
        elif _digest(b_tools[name]) != _digest(c_tools[name]):
            out.append(
                {
                    "component": f"tool {name}",
                    "before": _digest(b_tools[name]),
                    "after": _digest(c_tools[name]),
                }
            )
    return out
