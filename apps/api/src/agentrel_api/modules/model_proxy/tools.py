"""Did a tool change under an agent that did not? (ADR-0031)

An agent version is a fixed thing: its results stand for it. The descriptions of its tools are part
of what its model reads, and they may come from somewhere else, such as an MCP server that anyone
who runs it can edit. The model proxy records what was really offered, and this module compares:

* **Within the version**: one tool name with two definitions, in any of its runs. The version was not
  one thing, so its results do not stand for it. The policy rule `tool_definitions_stable` fails.
* **Since the baseline version**: what a reviewer is asked to look at, with the text before and after.
"""

import unicodedata
from collections import Counter, defaultdict
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import aggregate_order_by, insert
from sqlalchemy.orm import Session

from agentrel_api.modules.agents.models import AgentVersion
from agentrel_api.modules.evaluations.models import EvaluationRun, ScenarioExecution
from agentrel_api.modules.model_proxy.models import ModelToolSet, RunToolSet

MAX_SETS = 500  # different ones of a version that are compared; beyond that there is no verdict
Definitions = dict[str, dict[str, dict[str, Any]]]  # tool name -> digest -> definition


def remember(db: Session, run_id: UUID, av_id: UUID, seen: dict[str, Any]) -> None:
    """The tool sets of an execution that has just ended, for its run and version."""
    digests = {r["tool_set"] for r in seen["requests"] if r["in_trace"] and r.get("tool_set")}
    if digests:
        db.execute(
            insert(RunToolSet)
            .values([{"run_id": run_id, "agent_version_id": av_id, "digest": d} for d in sorted(digests)])
            .on_conflict_do_nothing()
        )


def _definitions(db: Session, agent_id: UUID, *where: Any) -> tuple[Definitions, dict[str, list[str]], bool]:
    """Every definition of each tool, for each digest the first runs that offered it, oldest first,
    and whether these are all: a set beyond the limit or without its text is one not compared."""
    # by digest: a version has many runs and few sets, and each set is read once
    seen = (
        select(
            RunToolSet.digest,
            func.min(RunToolSet.first_seen_at).label("first"),
            func.array_agg(aggregate_order_by(RunToolSet.run_id, RunToolSet.first_seen_at))[1:5].label(
                "runs"
            ),
        )
        .where(*where)
        .group_by(RunToolSet.digest)
        .order_by(func.min(RunToolSet.first_seen_at), RunToolSet.digest)
        .limit(MAX_SETS + 1)
        .subquery()
    )
    rows = db.execute(
        select(seen.c.runs, ModelToolSet.tools)
        .outerjoin(ModelToolSet, (ModelToolSet.digest == seen.c.digest) & (ModelToolSet.agent_id == agent_id))
        .order_by(seen.c.first, seen.c.digest)
    ).all()
    out: Definitions = defaultdict(dict)
    runs: dict[str, list[str]] = defaultdict(list)
    for run_ids, tools in rows[:MAX_SETS]:
        for t in tools or []:
            out[t["name"]].setdefault(t["digest"], t)
            runs[t["digest"]] += [r for x in run_ids if (r := str(x)) not in runs[t["digest"]]]
    return out, runs, len(rows) <= MAX_SETS and all(tools is not None for _, tools in rows)


def _parts(a: dict[str, Any], b: dict[str, Any]) -> list[str]:
    return [k for k in ("description", "parameters", "other") if a["parts"][k] != b["parts"][k]]


def _changed(definitions: Definitions) -> dict[str, list[str]]:
    """Tool -> the parts in which its definitions differ."""
    out: dict[str, list[str]] = {}
    for name, by_digest in sorted(definitions.items()):
        first, *others = by_digest.values()
        if others:
            differ = {p for o in others for p in _parts(first, o)}
            out[name] = [p for p in ("description", "parameters", "other") if p in differ]
    return out


def _since(before: Definitions, now: Definitions) -> dict[str, list[str]]:
    out = {}
    for name in sorted(set(before) | set(now)):
        if name not in before:
            out[name] = ["added"]
        elif name not in now:
            out[name] = ["removed"]
        elif set(before[name]) != set(now[name]):
            old, new = list(before[name].values())[-1], list(now[name].values())[-1]
            out[name] = _parts(old, new) or ["description"]
    return out


def _gaps(db: Session, run_id: UUID) -> Counter[str]:
    """Why executions of a run cannot say which tool definitions they offered."""
    out: Counter[str] = Counter()
    seen = db.execute(
        select(ScenarioExecution.status, ScenarioExecution.output["model_proxy"]).where(
            ScenarioExecution.run_id == run_id
        )
    )
    for status, s in seen:
        own = [r for r in (s or {}).get("requests", []) if r["in_trace"] and r["kind"] == "generation"]
        if not s:
            out["not_recorded" if status != "error" else "errored"] += 1
        elif not s["complete"]:
            out["incomplete"] += 1
        elif not own:
            out["no_model_call"] += 1
        elif s["untied"]:
            out["calls_without_traceparent"] += 1
        elif any(r.get("tool_set") is None for r in own):
            out["unreadable"] += 1
    return out


def policy_context(
    db: Session, av: AgentVersion, run_ids: list[UUID], baseline_run_id: UUID | None
) -> dict[str, Any]:
    mine, runs, whole = _definitions(db, av.agent_id, RunToolSet.agent_version_id == av.id)
    here, _, _ = _definitions(db, av.agent_id, RunToolSet.run_id.in_(run_ids))
    out: dict[str, Any] = {
        "tools": sorted(here),
        "not_all_compared": not whole,
        "remote": sorted(n for n, by in here.items() if any(t["remote"] for t in by.values())),
        "changed": [
            {"tool": n, "parts": parts, "definitions": {d: runs[d][:5] for d in mine[n]}}
            for n, parts in _changed(mine).items()
        ],
        "gaps": {str(r): dict(g) for r in run_ids if (g := _gaps(db, r))},
        "since_baseline": None,
    }
    base = db.get(EvaluationRun, baseline_run_id) if baseline_run_id else None
    if base is not None and base.agent_version_id != av.id:
        before, _, _ = _definitions(db, av.agent_id, RunToolSet.run_id == base.id)
        if before:
            out["since_baseline"] = _since(before, here)
    return out


def _visible(text: str) -> str:
    """Characters that do not show are written out: hidden text is a way to instruct a model."""
    return "".join(
        c if c in "\n\t" or unicodedata.category(c)[0] != "C" else f"\\u{{{ord(c):04x}}}" for c in text
    )


def _out(t: dict[str, Any], runs: list[str]) -> dict[str, Any]:
    return {
        "digest": t["digest"],
        "description": _visible(t["description"]),
        "parameters": _visible(t["parameters"]),
        "runs": runs[:5],
    }


def compared(
    db: Session, av: AgentVersion, run_ids: list[UUID], baseline_run_id: UUID | None
) -> dict[str, Any] | None:
    """The same comparison to read, with the text of what changed. None when the proxy saw nothing."""
    ctx = policy_context(db, av, run_ids, baseline_run_id)
    if not ctx["tools"]:
        return None
    mine, runs, _ = _definitions(db, av.agent_id, RunToolSet.agent_version_id == av.id)
    since = None
    if ctx["since_baseline"] is not None:
        before, b_runs, _ = _definitions(db, av.agent_id, RunToolSet.run_id == baseline_run_id)
        here, h_runs, _ = _definitions(db, av.agent_id, RunToolSet.run_id.in_(run_ids))

        def last(of: Definitions, at: dict[str, list[str]], name: str) -> dict[str, Any] | None:
            by = of.get(name)
            return _out(t := list(by.values())[-1], at[t["digest"]]) if by else None

        since = [
            {"tool": n, "parts": parts, "before": last(before, b_runs, n), "after": last(here, h_runs, n)}
            for n, parts in ctx["since_baseline"].items()
        ]
    return {
        "tools": ctx["tools"],
        "remote": ctx["remote"],
        "not_all_compared": ctx["not_all_compared"],
        "gaps": ctx["gaps"],
        "changed": [
            {**c, "definitions": [_out(t, runs[d]) for d, t in list(mine[c["tool"]].items())[:10]]}
            for c in ctx["changed"]
        ],
        "since_baseline": since,
    }
