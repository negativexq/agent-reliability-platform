"""Regression scenarios from failed executions.

A failure seen once should be tested forever. This builds a scenario draft that replays the exact
situation of one execution: same fixture, same agent input, same faults, same assertions. A
simulated conversation is frozen into the scripted user turns that were actually sent, so the
regression test is deterministic and needs no simulator. The draft is validated against the
scenario schema but not saved: the author reviews it and saves it through the normal scenario API.
"""

import re
from typing import Any

import yaml

from agentrel_api.modules.evaluations.cases import KNEW, MET
from agentrel_api.modules.evaluations.models import EvaluationResult, ScenarioExecution
from agentrel_api.modules.scenarios.schema import parse_scenario_yaml
from agentrel_api.modules.tracing import canaries

# Assertions that only make sense while a simulator drives the conversation.
SIMULATION_ONLY = {"simulation_termination"}
# Added by the platform when the case was built; the scenario schema re-adds them where needed.
AUTO_DESCRIPTIONS = {
    "chaos: faults were injected",
    MET,
    KNEW,
    "simulation.allowed_tools",
}
_SLUG_BAD = re.compile(r"[^a-z0-9\-_.]+")
# How tracing.normalize.mask_pii marks masked values: "[TR_NATIONAL_ID]"-style tags (a workspace
# rule's too: "[CUSTOMER_NO]") or "****1234" previews.
_MASKED = re.compile(r"\[[A-Z][A-Z0-9_]{2,}\]|\*{4}")


def _slug(case_key: str, execution_id: str) -> str:
    base = case_key.split(":", 1)[-1].lower()
    base = _SLUG_BAD.sub("-", base).strip("-.") or "case"
    return f"{base[:96]}-regression-{execution_id[:8]}"


class _Dumper(yaml.SafeDumper):
    pass


def _str_presenter(dumper: yaml.SafeDumper, data: str) -> yaml.Node:
    # double quotes for text with apostrophes, so 'x' is not written as ''x''
    style = "|" if "\n" in data else '"' if "'" in data else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style=style)


_Dumper.add_representer(str, _str_presenter)


def build_draft(ex: ScenarioExecution, results: list[EvaluationResult], run_name: str) -> dict[str, Any]:
    case = ex.case_snapshot or {}
    out = ex.output or {}
    notes: list[str] = []

    simulated = bool(case.get("simulation"))
    if simulated:
        steps = [canaries.restore(s) for s in (out.get("inputs") or []) if isinstance(s, str) and s.strip()]
        notes.append(
            f"The simulated conversation is frozen into the {len(steps)} user message(s) that were "
            "actually sent, so the test replays it exactly."
        )
    else:
        steps = [s for s in (case.get("steps") or []) if isinstance(s, str) and s.strip()]
    conversations = [
        {**c, "steps": [{"user": s} for s in c.get("steps") or []]} for c in case.get("conversations") or []
    ]
    if not steps and not conversations:
        raise ValueError("this execution recorded no user messages to replay")
    if any(_MASKED.search(s) for s in steps):
        notes.append(
            "Some user messages were masked when recorded (personal data). Check them before saving."
        )

    assertions: list[dict[str, Any]] = []
    dropped: list[str] = []
    for a in case.get("assertions") or []:
        if a.get("description") in AUTO_DESCRIPTIONS:
            continue
        if simulated and a.get("type") in SIMULATION_ONLY:
            dropped.append(a["type"])
            continue
        assertions.append(dict(a))
    if dropped:
        notes.append(
            f"Dropped {', '.join(sorted(set(dropped)))}: it only applies to simulated conversations."
        )
    if simulated and (case.get("simulation") or {}).get("allowed_tools") is not None:
        assertions.append(
            {
                "type": "trajectory",
                "allowed": case["simulation"]["allowed_tools"],
                "severity": "high",
                "description": "allowed tools carried over from the simulation",
            }
        )
    if not assertions:
        raise ValueError("this execution has no assertions that can be replayed")

    failing = [r for r in results if r.status in ("FAIL", "ERROR")]
    why = failing[0].reason.splitlines()[0][:300] if failing else (ex.error or ex.status)
    definition: dict[str, Any] = {
        "id": _slug(ex.case_key, str(ex.id)),
        "name": f"Regression: {ex.case_name or ex.case_key}"[:200],
        "description": (
            f"Replays execution {str(ex.id)[:8]} of run “{run_name}”, which {ex.status}. "
            f"Original failure: {why}"
        ),
        "category": case.get("category", "general"),
        "severity": case.get("severity", "medium"),
        "tags": sorted({*(case.get("tags") or []), "regression"}),
        "fixture": case.get("fixture") or {},
        "agent_input": case.get("agent_input") or {},
        **({"conversations": conversations} if conversations else {"steps": [{"user": s} for s in steps]}),
        **{k: case[k] for k in ("start", "pause_seconds") if case.get(k)},
        "assertions": assertions,
        "execution": {
            k: v
            for k, v in (case.get("execution") or {}).items()
            if k in ("repeat", "timeout_seconds", "environment")
        },
    }
    faults = [{k: v for k, v in f.items() if k != "source"} for f in case.get("faults") or []]
    if faults:
        definition["faults"] = faults
    if case.get("security"):
        definition["security"] = case["security"]
    # a canary only the simulated user carried is gone from the replay if they never said it
    placed = canaries.placed([definition["fixture"], definition["agent_input"], steps, conversations])
    if kept := [c for c in case.get("canaries") or [] if c in placed]:
        definition["canaries"] = kept
    lost = set(case.get("canaries") or []) - placed
    definition["assertions"] = [
        a for a in assertions if not (a.get("type") == "canary_boundary" and a.get("canary") in lost)
    ]
    if not definition["fixture"]:
        del definition["fixture"]
    if not definition["agent_input"]:
        del definition["agent_input"]
    if not definition["execution"]:
        del definition["execution"]

    source = yaml.dump(definition, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=10_000)
    parse_scenario_yaml(source)  # the draft must be a valid scenario; raises ValidationFailed otherwise
    return {
        "scenario_id": definition["id"],
        "yaml": source,
        "notes": notes,
        "failed_checks": [
            {"evaluator": r.evaluator, "control": r.control, "reason": r.reason[:300]} for r in failing
        ],
    }
