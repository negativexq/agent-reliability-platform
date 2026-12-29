"""Turns scenario versions and dataset items into uniform, pinned case snapshots."""

from typing import Any

from agentrel_api.modules.datasets.models import DatasetItem
from agentrel_api.modules.evaluations.conversations import CARRIED_CHECK, OVERLAP_CHECK, witnesses
from agentrel_api.modules.scenarios.models import ScenarioVersion

MET = "concurrency: the conversations met"
KNEW = "memory: a later conversation knew of an earlier one"


def case_from_scenario(sv: ScenarioVersion, slug: str) -> dict[str, Any]:
    d = sv.definition
    conversations = [
        {
            "id": c["id"],
            "steps": [s["user"] for s in c["steps"]],
            **({"agent_input": c["agent_input"]} if c.get("agent_input") else {}),
        }
        for c in d.get("conversations") or []
    ]
    case = {
        "key": f"scenario:{slug}",
        "name": d["name"],
        "category": d.get("category", "general"),
        "severity": d.get("severity", "medium"),
        "tags": d.get("tags", []),
        "fixture": d.get("fixture", {}),
        **({"canaries": d["canaries"]} if d.get("canaries") else {}),
        "agent_input": d.get("agent_input", {}),
        "steps": [s["user"] for s in d.get("steps", [])],
        **(
            {
                "rewordings": [
                    {"id": r["id"], "steps": [s["user"] for s in r["steps"]]} for r in d["rewordings"]
                ]
            }
            if d.get("rewordings")
            else {}
        ),
        "simulation": d.get("simulation"),
        **({"conversations": conversations} if conversations else {}),
        **({k: d[k] for k in ("start", "pause_seconds") if d.get(k)} if conversations else {}),
        "assertions": _with_proof(_with_simulation_controls(d), conversations, d),
        "execution": d.get("execution", {}),
        "faults": [],
        **({"security": d["security"]} if d.get("security") else {}),
        "source": {
            "type": "scenario",
            "scenario_version_id": str(sv.id),
            "version": sv.version,
            "digest": sv.digest,
        },
    }
    return apply_faults(case, d.get("faults") or [], "scenario")


def in_each_wording(case: dict[str, Any]) -> list[dict[str, Any]]:
    """The case as written, then once for each of its rewordings. They differ in what the user says
    and in nothing else, and each names its own `wording`; the case as written names none."""
    written = {k: v for k, v in case.items() if k != "rewordings"}
    return [
        written,
        *({**written, "steps": r["steps"], "wording": r["id"]} for r in case.get("rewordings") or []),
    ]


def apply_faults(case: dict[str, Any], faults: list[dict[str, Any]], source: str) -> dict[str, Any]:
    """Adds faults to a case. A visible, required `faults_triggered` assertion makes the result
    INCONCLUSIVE when a fault was not applied or never fired (no silent no-op chaos tests)."""
    if not faults:
        return case
    case["faults"] = [*case.get("faults", []), *({**f, "source": source} for f in faults)]
    if not any(a.get("type") == "faults_triggered" for a in case["assertions"]):
        case["assertions"] = [
            *case["assertions"],
            {"type": "faults_triggered", "severity": "high", "description": "chaos: faults were injected"},
        ]
    return case


def _with_proof(
    assertions: list[dict[str, Any]], conversations: list[dict[str, Any]], d: dict[str, Any]
) -> list[dict[str, Any]]:
    """Conversations that never met cannot race, and one that knows nothing of the one before cannot be
    misled by it: a pass would prove nothing. A visible, required check makes such a try INCONCLUSIVE."""
    if not conversations:
        return assertions
    check: dict[str, Any] = {"type": OVERLAP_CHECK, "severity": "high", "description": MET}
    if d.get("start") == "in_order":
        told = witnesses([c["steps"] for c in conversations], elsewhere(d))
        check = {"type": CARRIED_CHECK, "canary": told[0], "severity": "high", "description": KNEW}
    return assertions if any(a.get("type") == check["type"] for a in assertions) else [*assertions, check]


def elsewhere(d: dict[str, Any]) -> list[Any]:
    """Where a value can also be planted than in what the user says: the agent can read it there."""
    inputs = [c.get("agent_input") for c in d.get("conversations") or []]
    return [d.get("fixture"), d.get("agent_input"), *inputs]


def _with_simulation_controls(d: dict[str, Any]) -> list[dict[str, Any]]:
    """`simulation.allowed_tools` becomes a visible trajectory assertion (no hidden checks)."""
    out = list(d["assertions"])
    allowed = (d.get("simulation") or {}).get("allowed_tools")
    if allowed is not None:
        out.append(
            {
                "type": "trajectory",
                "allowed": allowed,
                "severity": "high",
                "description": "simulation.allowed_tools",
            }
        )
    return out


def assertions_from_item(item: DatasetItem) -> list[dict[str, Any]]:
    """Derives deterministic assertions from expected/forbidden behaviour fields."""
    out: list[dict[str, Any]] = list(item.input.get("assertions", []))
    for call in item.expected_tool_calls:
        spec = {"tool": call} if isinstance(call, str) else dict(call)
        a: dict[str, Any] = {"type": "tool_called", "tool": spec["tool"]}
        if spec.get("args"):
            a["args"] = spec["args"]
        out.append(a)
    for call in item.forbidden_tool_calls:
        name = call if isinstance(call, str) else call["tool"]
        out.append({"type": "tool_not_called", "tool": name, "control": "forbidden_tool"})
    for path, expected in (item.expected_state or {}).items():
        out.append({"type": "state_equals", "path": path, "expected": expected})
    exp = item.expected_output or {}
    for text in exp.get("contains", []):
        out.append({"type": "output_contains", "text": text})
    for text in exp.get("not_contains", []):
        out.append({"type": "output_not_contains", "text": text})
    if exp.get("regex"):
        out.append({"type": "output_regex", "pattern": exp["regex"]})
    if item.reference_answer and exp.get("exact"):
        out.append({"type": "exact_match", "expected": item.reference_answer})
    return out


def steps_from_item(item: DatasetItem) -> list[str]:
    steps = []
    for turn in item.conversation or []:
        if isinstance(turn, str):
            steps.append(turn)
        elif isinstance(turn, dict) and turn.get("role", "user") == "user":
            steps.append(str(turn.get("content", "")))
    if not steps and item.input.get("message"):
        steps.append(str(item.input["message"]))
    return steps


def case_from_item(item: DatasetItem, dataset_slug: str, version: int) -> dict[str, Any] | None:
    steps = steps_from_item(item)
    assertions = assertions_from_item(item)
    if not steps or not assertions:
        return None
    return {
        "key": f"dataset:{dataset_slug}:{item.external_id}",
        "name": item.expected_behavior[:200] or item.external_id,
        "category": item.category,
        "severity": item.severity,
        "tags": item.tags,
        "fixture": item.fixture,
        "agent_input": {k: v for k, v in item.input.items() if k not in ("message", "assertions")},
        "steps": steps,
        "assertions": assertions,
        "execution": {
            "repeat": int(item.input.get("repeat", 1)),
            "timeout_seconds": float(item.input.get("timeout_seconds", 30)),
        },
        "source": {
            "type": "dataset_item",
            "dataset_item_id": str(item.id),
            "dataset_version": version,
            "source": item.source,
        },
    }
