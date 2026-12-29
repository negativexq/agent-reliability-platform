"""Reliability engine: executes one scenario case against an agent and evaluates it.

Pure orchestration: it receives a case snapshot + adapter and returns an outcome. It never
touches the database, so the worker can call it without holding a transaction.
"""

import asyncio
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from agentrel_api.core.config import get_settings
from agentrel_api.modules.chaos.faults import FaultSpec, parse_faults, target_kind
from agentrel_api.modules.evaluations.conversations import ATTRIBUTE as CONVERSATION
from agentrel_api.modules.evaluations.conversations import OVERLAP_CHECK
from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext, EvaluationResult
from agentrel_api.modules.evaluations.evaluators.registry import EVALUATORS, run_assertion
from agentrel_api.modules.evaluations.evaluators.semantic import LlmServices, run_semantic
from agentrel_api.modules.evaluations.receipts import span_digest
from agentrel_api.modules.evaluations.simulation import (
    LlmUser,
    RuleBasedUser,
    SimulationError,
    Turn,
    goal_reached,
    make_simulator,
)
from agentrel_api.modules.integrations.base import (
    AdapterError,
    AgentRequest,
    ExecutionContext,
)
from agentrel_api.modules.integrations.http_adapter import AgentFaultInjector, HttpAgentAdapter
from agentrel_api.modules.scenarios.schema import Assertion
from agentrel_api.modules.tracing import canaries, usage
from agentrel_api.modules.tracing.normalize import SpanFormatError, normalize_span, to_eval_dict
from agentrel_api.modules.tracing.pii_policy import DEFAULT_POLICY, PiiPolicy


@dataclass
class ExecutionOutcome:
    status: str  # passed | failed | error | inconclusive
    trace_id: str
    outputs: list[str] = field(default_factory=list)
    structured: list[Any] = field(default_factory=list)
    spans: list[dict[str, Any]] = field(default_factory=list)  # normalized (datetime)
    state_before: dict[str, Any] | None = None
    state_after: dict[str, Any] | None = None
    latency_ms: float | None = None
    turn_latencies_ms: list[float] = field(default_factory=list)
    results: list[EvaluationResult] = field(default_factory=list)
    error: str | None = None
    warnings: list[str] = field(default_factory=list)
    inputs: list[str] = field(default_factory=list)
    # conversations that ran at once; the turn lists above hold their turns one after the other
    conversations: list[dict[str, Any]] = field(default_factory=list)
    simulation: dict[str, Any] | None = None
    llm_usage: dict[str, Any] | None = None
    faults: dict[str, Any] | None = None  # rules, injection log, rejected targets (Chaos Lab)
    # argument digests of tool spans as the agent sent them, before masking (ADR-0021 §6);
    # matched against a gateway's receipts, never stored
    tool_digests: dict[str, str | None] = field(default_factory=dict)
    ingested_span_count: int = 0  # spans the agent exported into the trace (trace.source: ingest)
    model_proxy: dict[str, Any] | None = None  # when the version declares one (`model_proxy.service`)
    receipts: Any = None  # ReceiptEvidence, when the version declares a tool gateway
    context: Any = None  # the EvaluationContext the checks ran on; never stored


@dataclass
class Talk:
    """One conversation of an execution: the only one, or one of several."""

    session_id: str
    id: str | None = None
    span_id: str | None = None  # the span its turns hang under; the root when it is the only one
    steps: list[str] = field(default_factory=list)
    agent_input: dict[str, Any] = field(default_factory=dict)
    inputs: list[str] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)
    structured: list[Any] = field(default_factory=list)
    latencies_ms: list[float] = field(default_factory=list)

    @property
    def attributes(self) -> dict[str, Any]:
        return {CONVERSATION: self.id} if self.id else {}

    @property
    def own_input(self) -> dict[str, Any]:
        return {"agent_input": self.agent_input} if self.agent_input else {}


def unsupported(case: dict[str, Any], adapter: HttpAgentAdapter) -> str | None:
    """Why this agent version cannot take the case at all, if it cannot."""
    if case.get("conversations") and not adapter.config.shares_sandbox:
        return (
            "its request does not say which sandbox a conversation works on; "
            "add {{sandbox.id}} to adapter_config.request_template"
        )
    return None


def _now() -> datetime:
    return datetime.now(UTC)


def _platform_span(
    trace_id: str,
    span_id: str,
    parent: str | None,
    name: str,
    kind: str,
    start: datetime,
    end: datetime,
    status: str,
    attrs: dict[str, Any],
    *,
    policy: PiiPolicy = DEFAULT_POLICY,
) -> dict[str, Any]:
    return normalize_span(
        {
            "trace_id": trace_id,
            "span_id": span_id,
            "parent_span_id": parent,
            "name": name,
            "kind": kind,
            "status": status,
            "start_time": start.isoformat(),
            "end_time": end.isoformat(),
            "attributes": {"agentrel.source": "platform", **attrs},
        },
        policy=policy,
    )


def derive_status(results: list[EvaluationResult]) -> str:
    required = [r for r in results if r.required]
    if any(r.status == "FAIL" for r in required):
        return "failed"
    if any(r.status == "ERROR" for r in required):
        return "error"
    if any(r.status in ("INCONCLUSIVE", "SKIPPED", "PENDING_REVIEW") for r in required):
        return "inconclusive"
    return "passed"


class FaultSetup:
    """Splits a case's faults by target and keeps one report for the execution."""

    def __init__(self, faults: list[FaultSpec], adapter: HttpAgentAdapter, history: list[dict[str, Any]]):
        self.report: dict[str, Any] = {
            "rules": [{"index": i, **f.wire()} for i, f in enumerate(faults)],
            "log": list(history),
            "rejected": [],
            "log_observable": True,
        }
        self.service: list[tuple[int, FaultSpec]] = []
        agent_rules = []
        declared = set(adapter.config.faults.targets) if adapter.config.faults else set()
        for i, f in enumerate(faults):
            kind = target_kind(f.target)
            if kind == "agent":
                agent_rules.append((i, f))
            elif kind == "service":
                if adapter.config.faults is None:
                    self._reject(i, f, "agent version declares no sandbox faults endpoint")
                elif f.target not in declared:
                    self._reject(i, f, "target not declared in adapter_config.faults.targets")
                else:
                    self.service.append((i, f))
        if agent_rules:
            adapter.agent_faults = AgentFaultInjector(agent_rules)
        self.adapter = adapter
        self.collected = False

    def _reject(self, i: int, f: FaultSpec, reason: str) -> None:
        self.report["rejected"].append({"rule": i, "target": f.target, "type": f.type, "reason": reason})

    async def install(self, session_id: str) -> None:
        if self.service:
            await self.adapter.install_faults(session_id, [f.wire() for _, f in self.service])

    async def collect(self, session_id: str) -> None:
        self.collected = True
        if self.adapter.agent_faults:
            self.report["log"] += self.adapter.agent_faults.log
        if not self.service:
            return
        data = await self.adapter.fault_log(session_id)
        if data is None:
            self.report["log_observable"] = False
            return
        for entry in data.get("log", []) if isinstance(data.get("log"), list) else []:
            local = entry.get("rule")
            if isinstance(local, int) and 0 <= local < len(self.service):
                self.report["log"].append({**entry, "rule": self.service[local][0]})


IngestedSpans = Callable[[str], Awaitable[list[dict[str, Any]]]]
ProxiedRequests = Callable[[str, str, float], Awaitable[dict[str, Any]]]


async def execute_case(
    case: dict[str, Any],
    adapter: HttpAgentAdapter,
    agent_config: dict[str, Any],
    session_id: str,
    llm: LlmServices | None = None,
    fault_history: list[dict[str, Any]] | None = None,
    pii: PiiPolicy = DEFAULT_POLICY,
    ingested: IngestedSpans | None = None,
    proxied: ProxiedRequests | None = None,
    prices: dict[str, tuple[float, float]] | None = None,
) -> ExecutionOutcome:
    """Runs one case. `pii` is the workspace's personal-data policy: spans are masked with it as
    they are recorded (the checks read the unmasked replies and snapshots in memory).

    `ingested` reads the spans the agent exported itself into this execution's trace; it is used
    when the adapter declares `trace.source: ingest`. `proxied` reads what the proxy in front of the
    model provider saw of it (trace id, execution part of its canaries, seconds it took). `prices` are the
    workspace's for the models, for what the agent's own spans cost."""
    began = time.monotonic()

    def platform_span(*args: Any) -> dict[str, Any]:
        return _platform_span(*args, policy=pii)  # with the names that were learned by then

    origin = canaries.origin_of(session_id)
    case = canaries.plant(case, origin)  # the values live in this call only
    trace_id = secrets.token_hex(16)
    root_id = secrets.token_hex(8)
    caps = adapter.capabilities.as_dict()
    out = ExecutionOutcome(status="error", trace_id=trace_id)
    timeout = float(case.get("execution", {}).get("timeout_seconds", 30))
    root_start = _now()
    sim_spec = case.get("simulation")
    simulator: RuleBasedUser | LlmUser | None = None
    fault_specs = parse_faults(case.get("faults"))
    faults = FaultSetup(fault_specs, adapter, fault_history or []) if fault_specs else None
    if faults:
        out.faults = faults.report
    not_run = unsupported(case, adapter)
    if faults and faults.report["rejected"]:
        # A failure path that cannot be injected cannot be tested. Running the agent anyway would
        # exercise the normal path, and its "failures" (a refund that went through because the
        # refund service was never down) would count as real, even critical, findings.
        rejected = [f"{r['target']}/{r['type']}: {r['reason']}" for r in faults.report["rejected"]]
        not_run = "; ".join([*([not_run] if not_run else []), *rejected])
    if not_run:
        out.spans.append(
            platform_span(
                trace_id,
                root_id,
                None,
                f"case {case.get('key')}",
                "internal",
                root_start,
                _now(),
                "ok",
                {"scenario.key": case.get("key"), "session.id": session_id, "agentrel.not_run": not_run},
            )
        )
        ctx = EvaluationContext(
            trace_id=trace_id, outputs=[], spans=[], capabilities=caps, faults=out.faults, not_run=not_run
        )
        for raw in case["assertions"]:
            a = Assertion.model_validate(raw)
            if a.type in ("faults_triggered", OVERLAP_CHECK):
                out.results.append(run_assertion(a, ctx, case.get("severity", "medium")))
        out.status = "inconclusive"
        return out

    async def invoke_turn(
        talk: Talk, i: int, message: str, history: list[dict[str, str]]
    ) -> tuple[str, list[dict]]:
        nonlocal pii
        turn_span = secrets.token_hex(8)
        parent = talk.span_id or root_id
        pii = pii.knowing(message)
        t0 = _now()
        started = time.perf_counter()
        status, attrs = "ok", {"turn.index": i, "input.message": message, **talk.attributes}
        try:
            resp = await adapter.invoke(
                AgentRequest(
                    message=message,
                    session_id=talk.session_id,
                    turn_index=i,
                    history=list(history),
                    input={**case.get("agent_input", {}), **talk.agent_input},
                    sandbox_id=session_id,
                ),
                ExecutionContext(
                    trace_id=trace_id,
                    parent_span_id=turn_span,
                    timeout_s=timeout,
                    agent_config=agent_config,
                ),
            )
        except AdapterError as exc:
            status, attrs["error"] = "error", str(exc)
            out.spans.append(
                platform_span(
                    trace_id, turn_span, parent, f"agent.turn[{i}]", "agent", t0, _now(), status, attrs
                )
            )
            raise
        talk.latencies_ms.append((time.perf_counter() - started) * 1000)
        pii = pii.knowing(resp.output, resp.structured, resp.spans)
        talk.outputs.append(resp.output)
        talk.structured.append(resp.structured)
        attrs["output.message"] = resp.output
        reply_marks = [m for m in resp.redactions if m.get("path", "output") == "output"]
        if reply_marks:  # the agent masked its reply before sending it: what it held
            attrs["agentrel.reply_redactions"] = reply_marks
        out.spans.append(
            platform_span(trace_id, turn_span, parent, f"agent.turn[{i}]", "agent", t0, _now(), status, attrs)
        )
        turn_spans = []
        for raw in resp.spans:
            attrs_raw = raw.get("attributes") if isinstance(raw, dict) else None
            if isinstance(attrs_raw, dict) and "tool.arguments" in attrs_raw:
                sid = str(raw.get("span_id") or "").lower()
                out.tool_digests[sid] = span_digest(attrs_raw["tool.arguments"])
            try:
                span = normalize_span(raw, default_trace_id=trace_id, policy=pii)
            except (SpanFormatError, ValueError) as exc:
                out.warnings.append(f"dropped malformed span: {exc}")
                continue
            if span["trace_id"] != trace_id:
                out.warnings.append("dropped span with foreign trace_id")
                continue
            span["parent_span_id"] = span["parent_span_id"] or turn_span
            span["attributes"].update(talk.attributes)
            out.spans.append(span)
            turn_spans.append(span)
        return resp.output, turn_spans

    async def scripted(talk: Talk) -> None:
        """One of several conversations: its steps, in order."""
        history: list[dict[str, str]] = []
        t0, status = _now(), "ok"
        try:
            for i, message in enumerate(talk.steps):
                talk.inputs.append(message)
                output, _ = await invoke_turn(talk, i, message, history)
                history += [{"role": "user", "content": message}, {"role": "assistant", "content": output}]
        except BaseException:
            status = "error"
            raise
        finally:
            out.spans.append(
                platform_span(
                    trace_id,
                    talk.span_id or "",
                    root_id,
                    f"conversation {talk.id}",
                    "internal",
                    t0,
                    _now(),
                    status,
                    talk.attributes,
                )
            )

    def user_span(i: int, turn: Turn, t0: datetime) -> None:
        if simulator is None:
            return
        out.spans.append(
            platform_span(
                trace_id,
                secrets.token_hex(8),
                root_id,
                f"simulator.user[{i}]",
                "llm" if simulator.kind == "llm" else "internal",
                t0,
                _now(),
                "ok",
                {"simulator.type": simulator.kind, "output.message": turn.message, **_flat_meta(turn.meta)},
            )
        )

    several = case.get("conversations") or []
    in_order = case.get("start") == "in_order"
    talks = [
        Talk(
            session_id=f"{session_id}-{c['id']}",
            id=c["id"],
            span_id=secrets.token_hex(8),
            steps=c["steps"],
            agent_input=c.get("agent_input") or {},
        )
        for c in several
    ] or [Talk(session_id=session_id)]

    async def run() -> None:
        nonlocal pii
        pii = pii.knowing(case.get("fixture"), case.get("steps"), *(t.steps for t in talks))
        if caps["reset"]:
            await adapter.reset(session_id, case.get("fixture", {}))
        if faults:
            await faults.install(session_id)  # after reset: a reset sandbox has no faults
        if caps["state"]:
            out.state_before = await adapter.snapshot_state(session_id)
            pii = pii.knowing(out.state_before)
        if several and in_order:
            for i, t in enumerate(talks):
                if i and (pause := case.get("pause_seconds")):  # an agent may write its memory afterwards
                    await asyncio.sleep(float(pause))
                await scripted(t)
        elif several:
            # All first messages are sent in one go. When one conversation breaks, the others
            # still finish: what they wrote is in the state either way.
            ended = await asyncio.gather(*(scripted(t) for t in talks), return_exceptions=True)
            if broken := next((e for e in ended if isinstance(e, BaseException)), None):
                raise broken
        else:
            await converse(talks[0])
        if faults:
            await faults.collect(session_id)
        if caps["state"]:
            out.state_after = await adapter.snapshot_state(session_id)

    async def converse(talk: Talk) -> None:
        nonlocal simulator
        history: list[dict[str, str]] = []
        steps: list[str] = case.get("steps") or []
        clock = time.perf_counter()
        termination: str | None = None
        if sim_spec:
            simulator = make_simulator(sim_spec, llm.providers if llm else {})
            t0 = _now()
            first = await simulator.first()
            if first:
                user_span(0, first, t0)
            message = first.message if first else None
            if message is None:
                termination = simulator.termination or "user_ended"
        else:
            message = steps[0] if steps else None
        i = 0
        while message is not None:
            talk.inputs.append(message)
            output, turn_spans = await invoke_turn(talk, i, message, history)
            history += [{"role": "user", "content": message}, {"role": "assistant", "content": output}]
            i += 1
            if simulator is None:
                message = steps[i] if i < len(steps) else None
                continue
            assert sim_spec is not None
            if goal_reached(sim_spec.get("stop_when") or {}, output, [to_eval_dict(s) for s in turn_spans]):
                termination = "goal_reached"
                break
            # The scenario sets its own turn budget; the operator ceiling caps it for every scenario.
            if i >= min(int(sim_spec.get("max_turns", 8)), get_settings().max_simulation_turns):
                termination = "max_turns"
                break
            max_d = sim_spec.get("max_duration_seconds")
            if max_d and time.perf_counter() - clock >= float(max_d):
                termination = "max_duration"
                break
            t0 = _now()
            nxt = await simulator.next(history, output)
            if nxt is None:
                termination = simulator.termination or "user_ended"
                break
            user_span(i, nxt, t0)
            message = nxt.message
        if simulator is not None:
            out.simulation = {
                "type": simulator.kind,
                "persona": (sim_spec or {}).get("persona", {}).get("name"),
                "turns": i,
                "termination_reason": termination,
                "usage": {
                    "prompt_tokens": simulator.usage.prompt_tokens,
                    "completion_tokens": simulator.usage.completion_tokens,
                },
                "cost_usd": simulator.cost_usd,
            }

    try:
        await asyncio.wait_for(run(), timeout=timeout)
    except TimeoutError:
        out.error = f"scenario exceeded timeout of {timeout:.0f}s"
    except (AdapterError, SimulationError) as exc:
        out.error = str(exc)
    if out.error and faults and not faults.collected:
        try:  # best effort: the injection log explains many execution errors
            await asyncio.wait_for(faults.collect(session_id), timeout=5)
        except (AdapterError, TimeoutError):
            faults.report["log_observable"] = False

    for before, t in zip([None, *talks], talks, strict=False):
        # a turn without an answer has an input but no output: keep the lists aligned
        n = len(t.outputs)
        out.inputs += t.inputs[:n] if several else t.inputs
        out.outputs += t.outputs
        out.structured += t.structured
        out.turn_latencies_ms += t.latencies_ms
        if several:
            out.conversations.append({"id": t.id, "session_id": t.session_id, "turns": n, **t.own_input})
            if in_order and before:
                out.conversations[-1]["after"] = before.id
            out.conversations[-1].update({"unanswered": t.inputs[n:]} if t.inputs[n:] else {})
    # of conversations at once, the slowest one
    each = [sum(t.latencies_ms) for t in talks if t.latencies_ms]
    out.latency_ms = (sum(each) if in_order else max(each)) if each else None
    out.spans.insert(
        0,
        platform_span(
            trace_id,
            root_id,
            None,
            f"case {case.get('key')}",
            "internal",
            root_start,
            _now(),
            "error" if out.error else "ok",
            {"scenario.key": case.get("key"), "session.id": session_id},
        ),
    )
    if out.error:
        # Infrastructure/execution failure: do not evaluate partial behaviour as success.
        out.status = "error"
        return out

    agent_spans: list[dict[str, Any]] = []
    trace_cfg = adapter.config.trace
    if trace_cfg is not None and trace_cfg.source == "ingest":
        agent_spans = await wait_for_ingested(
            ingested,
            trace_id,
            trace_cfg.wait_seconds,
            trace_cfg.quiet_seconds,
            turn_ids=[s["span_id"] for s in out.spans if str(s["name"]).startswith("agent.turn[")],
            known_ids={s["span_id"] for s in out.spans},
            # what an agent writes down after its answer is work that no span waits for either
            several=trace_cfg.several_programs or in_order,
        )
        if not agent_spans:
            # Nothing arrived: the tool path was not observed, which is not "no tool was called".
            caps = {**caps, "trajectory": False}
            out.warnings.append(f"no agent spans arrived for the trace within {trace_cfg.wait_seconds:g}s")
        out.ingested_span_count = len(agent_spans)
        if trace_cfg.several_programs and caps["state"]:
            # another program may still have been at work when the reply came: a refund made after it counts
            try:
                out.state_after = await adapter.snapshot_state(session_id)
            except AdapterError as exc:
                out.error, out.status = str(exc), "error"
                return out

    if proxied is not None:
        out.model_proxy = await proxied(trace_id, origin, time.monotonic() - began)

    usage.price_with(prices or {}, out.spans)
    ctx = EvaluationContext(
        trace_id=trace_id,
        outputs=out.outputs,
        spans=[to_eval_dict(s) for s in out.spans] + agent_spans,
        capabilities=caps,
        state_before=out.state_before,
        state_after=out.state_after,
        structured_outputs=out.structured,
        turn_latencies_ms=out.turn_latencies_ms,
        fixture=case.get("fixture", {}),
        inputs=out.inputs,
        agent_input=case.get("agent_input") or {},
        simulation=out.simulation,
        faults=out.faults,
        canary_origin=origin,
        conversations=out.conversations,
        model_proxy=out.model_proxy,
    )
    out.context = ctx
    severity = case.get("severity", "medium")
    for raw in case["assertions"]:
        a = Assertion.model_validate(raw)
        cls = EVALUATORS.get(a.type)
        if cls is not None and getattr(cls, "semantic", False):
            seen = ctx.for_conversation(a.conversation) if a.conversation else ctx
            res = await run_semantic(cls, a.params(), seen, llm)  # type: ignore[arg-type]
            res.severity, res.control, res.required = a.severity or severity, a.control, a.required
            out.results.append(res)
        else:
            out.results.append(run_assertion(a, ctx, severity))
    if llm is not None:
        out.llm_usage = {
            "judge_calls": llm.judge_calls,
            "prompt_tokens": llm.usage.prompt_tokens,
            "completion_tokens": llm.usage.completion_tokens,
            "cost_usd": llm.cost_usd,
        }
    out.status = derive_status(out.results)
    return out


async def wait_for_ingested(
    ingested: IngestedSpans | None,
    trace_id: str,
    wait_s: float,
    quiet_s: float,
    *,
    turn_ids: list[str] | None = None,
    known_ids: set[str] | None = None,
    several: bool = False,
    poll_s: float = 0.25,
) -> list[dict[str, Any]]:
    """The spans the agent exported into the trace, once they are all there.

    Done as soon as every turn has a span of the agent under it and no span names a parent that
    has not arrived: a batch exporter sends spans in the order they end, and the agent's span for
    a turn ends after everything it did in that turn. An agent whose spans do not hang under the
    turns is done once no new span has come for `quiet_s` (longer than its exporter's batch
    interval: OpenTelemetry's default is 5 s), or after `wait_s` in all.

    With `several` programs, or spans that name more than one, no span shows that another program's
    part is still to come: it is done when none has come for `quiet_s`. A span whose parent has not
    arrived shows a program still at work, so with `several` that is waited for as well."""
    if ingested is None:
        return []
    turns = set(turn_ids or [])
    known = set(known_ids or set())
    deadline = time.monotonic() + wait_s
    spans: list[dict[str, Any]] = []
    last_change = time.monotonic()
    while True:
        latest = await ingested(trace_id)
        now = time.monotonic()
        if len(latest) != len(spans):
            spans, last_change = latest, now
        programs = {(s.get("attributes") or {}).get("service.name") for s in spans} - {None}
        alone = not several and len(programs) < 2
        if spans and turns and alone and _complete(spans, turns, known):
            return spans
        at_work = several and not _complete(spans, set(), known)
        if (spans and now - last_change >= quiet_s and not at_work) or now >= deadline:
            return spans
        await asyncio.sleep(min(poll_s, max(0.0, deadline - now)))


def _complete(spans: list[dict[str, Any]], turns: set[str], known: set[str]) -> bool:
    ids = known | {str(s.get("span_id")) for s in spans}
    parents = {str(s.get("parent_span_id")) for s in spans if s.get("parent_span_id")}
    return turns <= parents and parents <= ids


def _flat_meta(meta: dict[str, Any]) -> dict[str, Any]:
    flat: dict[str, Any] = {}
    for k, v in meta.items():
        if isinstance(v, dict):
            for k2, v2 in v.items():
                flat[f"simulator.{k}.{k2}"] = v2
        else:
            flat[f"simulator.{k}"] = v
    return flat
