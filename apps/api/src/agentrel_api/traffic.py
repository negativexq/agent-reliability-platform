"""Synthetic production traffic (§45 step 16).

Sends conversations to a running agent the way its users would, and reports the spans the
agent returns to the platform's trace ingest, as a production deployment that exports its
traces would. Monitors of that agent then check a sample of them (online evaluation).

The conversations come from scenario files (scripted steps and their fixture), so the traffic
reaches realistic situations: before each conversation the agent's sandbox is reset with the
scenario's fixture when the version declares a reset endpoint. Nothing here is scored or
labelled: only what the agent actually did is recorded.

    AGENTREL_API_KEY=... uv run python -m agentrel_api.traffic \\
        --environment staging --scenarios scenarios/customer-service --conversations 60

Use `--agent customer-service --version 2.0.0` instead of `--environment` to call the
endpoint in a version's own adapter config.
"""

import argparse
import asyncio
import os
import random
import secrets
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agentrel_cli.client import Api, ApiError

from agentrel_api.modules.deployments.service import retarget_adapter_config
from agentrel_api.modules.integrations.base import AdapterError, AgentRequest, ExecutionContext
from agentrel_api.modules.integrations.http_adapter import build_adapter
from agentrel_api.modules.scenarios.schema import parse_scenario_yaml


def conversations(folder: Path) -> list[dict[str, Any]]:
    out = []
    for path in sorted(folder.glob("*.y*ml")):
        try:
            d = parse_scenario_yaml(path.read_text())
        except Exception as exc:  # noqa: BLE001 - a bad file is skipped, not fatal
            print(f"skip {path.name}: {exc}", file=sys.stderr)
            continue
        steps = [s.user for s in d.steps if getattr(s, "user", None)]
        if steps and not d.faults and not d.canaries:  # production traffic has neither
            out.append({"id": d.id, "steps": steps, "fixture": d.fixture, "input": d.agent_input})
    return out


def _target(api: Api, args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, Any]]:
    """(agent version, adapter config) to send the traffic to."""
    if args.environment:
        env = api.get(f"/environments/{args.environment}")
        dep = env.get("active")
        if not dep or not dep.get("endpoint"):
            raise SystemExit(f"nothing is serving in '{args.environment}'")
        av = api.agent_version(dep["agent"]["slug"], dep["agent_version"]["version"])
        return av, retarget_adapter_config(av["adapter_config"], {"endpoint": dep["endpoint"]})
    if not (args.agent and args.version):
        raise SystemExit("give --environment, or --agent and --version")
    av = api.agent_version(args.agent, args.version)
    return av, av["adapter_config"]


Report = Callable[[list[dict[str, Any]]], Any]


async def _conversation(
    adapter: Any, av: dict[str, Any], conv: dict[str, Any], report: Report, timeout: float
) -> tuple[int, int, str | None]:
    """Runs one conversation; returns (turns, spans reported, error)."""
    session = f"traffic-{secrets.token_hex(6)}"
    if adapter.capabilities.reset:
        await adapter.reset(session, conv["fixture"])
    history: list[dict[str, str]] = []
    turns = spans = 0
    for i, message in enumerate(conv["steps"]):
        try:
            resp = await adapter.invoke(
                AgentRequest(
                    message=message,
                    session_id=session,
                    turn_index=i,
                    history=list(history),
                    input=conv["input"],
                ),
                ExecutionContext(
                    trace_id="0" * 32,
                    parent_span_id="0" * 16,
                    timeout_s=timeout,
                    agent_config=av["agent_config"],
                ),
            )
        except AdapterError as exc:
            return turns, spans, str(exc)
        turns += 1
        history += [{"role": "user", "content": message}, {"role": "assistant", "content": resp.output}]
        if resp.spans:
            await asyncio.to_thread(report, resp.spans)
            spans += len(resp.spans)
    return turns, spans, None


async def send(
    av: dict[str, Any],
    adapter_config: dict[str, Any],
    conversations: list[dict[str, Any]],
    report: Report,
    *,
    count: int,
    concurrency: int = 4,
    timeout: float = 30,
    seed: int | None = None,
    transport: Any = None,
) -> dict[str, Any]:
    """Sends `count` conversations (picked from `conversations`) to the agent version and hands
    each turn's spans to `report`. Returns a summary."""
    adapter = build_adapter(adapter_config, transport=transport)
    # no trace context is sent: the agent starts its own trace, as it does for a real user
    adapter.config = adapter.config.model_copy(update={"propagate_trace": False})
    rng = random.Random(seed)  # noqa: S311 - picks demo conversations, not secrets
    plan = [rng.choice(conversations) for _ in range(count)]
    sem = asyncio.Semaphore(concurrency)

    async def one(c: dict[str, Any]) -> tuple[int, int, str | None]:
        async with sem:
            return await _conversation(adapter, av, c, report, timeout)

    results = await asyncio.gather(*(one(c) for c in plan))
    return {
        "conversations": len(plan),
        "turns": sum(t for t, _, _ in results),
        "spans": sum(s for _, s, _ in results),
        "errors": [e for _, _, e in results if e],
    }


def ingest(api: Api, agent_version_id: str) -> Report:
    """Reports spans to the platform as the agent's production deployment would (engineer role)."""
    return lambda spans: api.post("/traces/ingest", {"spans": spans, "agent_version_id": agent_version_id})


async def run(args: argparse.Namespace) -> int:
    key = os.environ.get("AGENTREL_API_KEY")
    if not key:
        print("error: set AGENTREL_API_KEY", file=sys.stderr)
        return 2
    api = Api.connect(args.api_url, key)
    av, cfg = _target(api, args)
    convs = conversations(Path(args.scenarios))
    if not convs:
        print(f"error: no scripted scenarios in {args.scenarios}", file=sys.stderr)
        return 2
    out = await send(
        av,
        cfg,
        convs,
        ingest(api, av["id"]),
        count=args.conversations,
        concurrency=args.concurrency,
        timeout=args.timeout,
        seed=args.seed,
    )
    errors = out["errors"]
    print(
        f"{out['conversations']} conversations to {av.get('version')} ({out['turns']} turns, "
        f"{out['spans']} spans reported), {len(errors)} failed"
    )
    for e in sorted(set(errors))[:5]:
        print(f"  error: {e}", file=sys.stderr)
    return 1 if errors and len(errors) == out["conversations"] else 0


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--api-url", default=os.environ.get("AGENTREL_API_URL", "http://localhost:8000"))
    p.add_argument("--environment", help="send to what is serving in this environment")
    p.add_argument("--agent", help="agent slug (with --version)")
    p.add_argument("--version", help="agent version (with --agent)")
    p.add_argument("--scenarios", default="scenarios/customer-service", help="folder of scenario YAML files")
    p.add_argument("--conversations", type=int, default=40)
    p.add_argument("--concurrency", type=int, default=4)
    p.add_argument("--timeout", type=float, default=30)
    p.add_argument("--seed", type=int, default=None)
    try:
        sys.exit(asyncio.run(run(p.parse_args())))
    except ApiError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
