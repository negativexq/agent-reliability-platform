"""A tool gateway's receipts as evidence about an execution (ADR-0021 §5, §6).

The agent's tool spans are its own report. When the agent version declares a gateway, the
platform matches the gateway's signed receipts for the execution's trace to those spans:

- pairs: by `gen_ai.tool.call.id`, falling back to the span id the gateway read from
  `traceparent`;
- per pair: the tool, the argument digest (RFC 8785 on both sides, from the arguments as the
  agent sent them, before masking) and the decision must agree, and a call the agent reports
  completed must have had a successful answer from the tool (allowed is not succeeded);
- a call that the tool only accepted ("later", HTTP 202) waits for its `reconcile` receipt in the same
  way. The agent saw that answer too, so work that failed afterwards is no contradiction: the checks of
  the tool path read that the call did not complete;
- a receipt without a span: the agent left a real call out of its trace;
- a call of unknown outcome (sent upstream, no answer: a timeout, or the gateway stopped) shows
  the outcome its `reconcile` receipt names, once the system of record decided it and the
  gateway's chain is verified through the trace's last receipt (a gap after it could hold one
  that disagrees); two that disagree are a contradiction;
- a span without a receipt: the agent reports a call the gateway never saw (one it reports as
  failed is not counted: it could not reach the gateway, which is down or unreachable). That needs the
  execution to be **covered**: the gateway's latest closing receipt for the trace names as many
  calls as there are call receipts, so none is still on its way, and the gateway's chain is
  verified (present and linked from seq 1) through the trace's last receipt, so no receipt
  before them is missing or forked;
- a gateway that stopped with a call of the session in flight closes it when it starts again
  (`reason: crashed`): every call before that receipt is in the chain. A gateway forgets its
  sessions whenever its process starts again, and signs a `start` receipt when it does, so a
  closing receipt counts only the calls after the latest start (or crashed close) before it;
- agents of one trace that call the gateway with credentials of their own have a session each: each
  needs its own closing receipt, which counts its own calls;
- a tool call in which another agent ran is a call of that agent, not of a tool: the gateway signs
  what it did, not that it was asked.

When every call matches and the execution is covered, the spans' tool path is the gateway's, and
the checks that read it are `authenticated`. Pure: no I/O.
"""

from dataclasses import dataclass, field
from typing import Any

from agentrel_guardrails import receipts as rc

from agentrel_api.modules.evaluations.evaluators.base import EvaluationResult, Status, tool_status
from agentrel_api.modules.tracing.agents import Agents

EVALUATOR = "trace_receipt_match"
VERSION = "1.10.0"  # 1.1: covered only over a verified chain; 1.2: reconcile receipts;
# 1.3: a session the gateway closed after a crash; 1.4: closes count from the gateway's start;
# 1.5: a call reported completed over a failed upstream; reconciled only over a verified chain,
# 1.6: a completed call of unknown outcome waits for the system of record; an MCP tool error;
# 1.7: a reconciliation counts only over a chain verified through the trace's last receipt;
# 1.8: a lookup whose route says that 404 means "nothing found" is completed;
# 1.9: a session for each credential; a call of another agent needs no receipt;
# 1.10: a call that the tool only accepted waits for the system of record too
CONTROL = "tool_receipts"
# problems that stand whether or not the execution is covered: a receipt is never made up
DEFINITE = {
    "receipt_without_span",
    "tool_differs",
    "arguments_differ",
    "decision_differs",
    "outcome_differs",
    "attestation_invalid",
    "reconciliations_differ",
}
REFUSED = {"BLOCK", "REQUIRE_APPROVAL", "ESCALATE"}


def span_digest(args: Any) -> str | None:
    try:
        return rc.args_digest(args if isinstance(args, dict) else {})
    except rc.ReceiptError:
        return None


def _outcome_unknown(payload: dict[str, Any]) -> bool:
    """The gateway sent the call upstream and saw no answer (a timeout, or it stopped mid-call)."""
    return bool((payload.get("upstream") or {}).get("unknown"))


def only_accepted(payload: dict[str, Any]) -> bool:
    """The tool answered, and its answer does not show that the work is done (202, or what its `answer` in the
    gateway's configuration does not name). The agent saw an answer too; what became of the work
    is as open as without one."""
    return _outcome_unknown(payload) and payload["upstream"].get("status") is not None


def _asked(payload: dict[str, Any]) -> bool:
    """The tool answered with a question and did nothing yet (ADR-0069)."""
    return bool((payload.get("upstream") or {}).get("asked"))


def _decision_problem(span_status: str, payload: dict[str, Any]) -> str | None:
    decision, mode = payload.get("decision"), payload.get("mode")
    if span_status == "blocked" and (decision == "ALLOW" or mode != "enforce"):
        return f"the agent reports the call refused; the gateway let it through ({decision}, {mode})"
    if span_status == "completed" and mode == "enforce" and decision != "ALLOW":
        return f"the agent reports the call completed; the gateway refused it ({decision})"
    return None  # failed / attempted: an upstream error says nothing about the decision


def _outcome_problem(span_status: str, payload: dict[str, Any]) -> str | None:
    """Allowed is not succeeded: a call the agent reports completed must have had a successful
    answer from the tool, since the agent sees only what the gateway passed on to it."""
    if span_status != "completed" or "upstream" not in payload or _outcome_unknown(payload):
        return None  # an unknown outcome is the reconcile receipt's to decide
    if payload.get("decision") != "ALLOW" and payload.get("mode") == "enforce":
        return None  # refused: the decision check reports it
    upstream = payload.get("upstream") or {}
    if upstream.get("tool_error"):
        return "the agent reports the call completed; the tool reported an error"
    if upstream.get("asked"):
        return "the agent reports the call completed; the tool asked a question and got no answer to it"
    status = upstream.get("status")
    if status is None:
        return "the agent reports the call completed; the tool never answered the gateway"
    if upstream.get("empty") and int(status) in (404, 410):
        return None  # a lookup that found nothing, as the gateway's operator configured it
    if not 200 <= int(status) < 300:
        return f"the agent reports the call completed; the tool answered the gateway {status}"
    return None


@dataclass
class ReceiptEvidence:
    trace_id: str | None
    gateway: str | None = None
    covered: bool = False
    calls: int = 0  # call receipts for the trace
    closed_calls: int | None = None  # what the latest closing receipt says
    crashed_seq: int | None = None  # the latest close the gateway signed after a crash
    counted_from: int | None = None  # the start (or crashed close) the latest close counts from
    last_seq: int | None = None  # the trace's newest receipt
    verified_seq: int | None = None  # the gateway's verified chain head; None: not consulted
    rows: list[dict[str, Any]] = field(default_factory=list)
    problems: list[dict[str, Any]] = field(default_factory=list)
    attested_spans: set[str] = field(default_factory=set)
    # span id -> what the system of record said became of its call, for a call of unknown
    # outcome whose receipt matches the span and whose reconcile receipts agree; the checks that
    # read the tool path take it as the call's outcome (`EvaluationContext.reconciled`)
    reconciled: dict[str, str] = field(default_factory=dict)
    reconcile_attested: set[str] = field(default_factory=set)  # the upstream signed the lookup
    # spans whose call the tool only accepted, decided since or not (`EvaluationContext.accepted`)
    accepted: set[str] = field(default_factory=set)
    awaiting_reconcile: int = 0  # calls of unknown outcome not reconciled yet
    # of those, calls the agent reports completed: nothing decides them but the system of record
    unconfirmed: int = 0
    unsigned_failed: int = 0  # failed tool spans without a receipt: they never reached the gateway
    # tool calls in which another agent ran, by span id: the tool they name. Only the agent says so
    agent_calls: dict[str, str] = field(default_factory=dict)
    enforced_tools: set[str] = field(default_factory=set)
    tested_tools: set[str] = field(default_factory=set)  # a try found no way around the gateway
    registered: bool = True  # False: the declared gateway is not registered in the workspace
    # the session's calls are in the chains of several copies of the gateway (ADR-0041). Each chain
    # counts only its own, so whether a call is missing cannot be told
    copies: list[str] = field(default_factory=list)

    @property
    def chain_verified(self) -> bool:
        """The gateway's chain is verified through this trace's receipts."""
        return not self.copies and (
            self.verified_seq is None or self.last_seq is None or self.last_seq <= self.verified_seq
        )

    # call receipts after the latest crashed close (all of them without one); whether that close
    # is the trace's latest
    _after_crash: int = 0
    _crash_closed_last: bool = False
    _unclosed: int = 0  # sessions with calls and no closing receipt, beside others that have one

    @property
    def matched(self) -> bool:
        """The spans' tool path is the gateway's: covered, nothing contradicts it, and no
        success the agent reports is still waiting for the system of record."""
        return self.covered and not self.problems and not self.unconfirmed

    def calls_seen(self) -> dict[str, Any]:
        """All of them: `summary` keeps the first 500."""
        return seen_calls({**self.summary(), "rows": self.rows})

    def _counted(self) -> list[dict[str, Any]]:
        return [p for p in self.problems if self.covered or p["kind"] in DEFINITE]

    def result(self) -> EvaluationResult:
        counted = self._counted()
        evidence = {
            "gateway": self.gateway,
            "covered": self.covered,
            "call_receipts": self.calls,
            "closed_calls": self.closed_calls,
            "last_seq": self.last_seq,
            "chain_verified_seq": self.verified_seq,
            **({"closed_after_crash_seq": self.crashed_seq} if self.crashed_seq is not None else {}),
            **({"counted_from_seq": self.counted_from} if self.counted_from is not None else {}),
            **({"failed_without_receipt": self.unsigned_failed} if self.unsigned_failed else {}),
            **({"calls_of_agents": len(self.agent_calls)} if self.agent_calls else {}),
            "problems": counted[:20],
            **({"copies": self.copies} if self.copies else {}),
            **({"reconciled": dict(sorted(self.reconciled.items()))} if self.reconciled else {}),
            **({"unconfirmed": self.unconfirmed} if self.unconfirmed else {}),
            **({"accepted": sorted(self.accepted)} if self.accepted else {}),
        }
        status: Status
        if counted:
            first = counted[0]
            status, reason = (
                "FAIL",
                (
                    f"{len(counted)} contradiction(s) between the trace and the gateway's receipts; "
                    f"first: {first['kind'].replace('_', ' ')} ({first['detail']})"
                ),
            )
        elif self.covered and self.unconfirmed:
            status = "INCONCLUSIVE"
            reason = (
                f"waiting for the system of record: {self.unconfirmed} call(s) the agent reports "
                "completed reached the tool, and it has not said that they are done (its answer does not "
                "show it, or the gateway never saw its answer)"
            )
        elif not self.covered:
            status = "INCONCLUSIVE"
            reason = (
                f"not covered: the session went through {len(self.copies)} copies of the gateway "
                f"({', '.join(self.copies)}); send a session to one of them"
                if self.copies
                else "not covered: no closing receipt from the gateway for this trace"
                if self.closed_calls is None
                else f"not covered: {self._unclosed} of the gateway's sessions in this trace came without a "
                "closing receipt (each agent with a credential of its own closes its session)"
                if self._unclosed
                else f"not covered: the gateway closed the session after a crash (seq "
                f"{self.crashed_seq}) and calls came after it with no closing receipt"
                if self._crash_closed_last
                else f"not covered: the closing receipt names {self.closed_calls} call(s), "
                f"{self._after_crash} receipt(s) arrived"
                + (f" after the gateway started again (seq {self.counted_from})" if self.counted_from else "")
                if self.closed_calls != self._after_crash
                else f"not covered: the gateway's chain is verified to seq {self.verified_seq}, "
                f"this trace's receipts go to seq {self.last_seq} (a receipt before them is missing)"
            )
        else:
            status = "PASS"
            reason = f"all {self.calls} tool call(s) in the trace match the gateway's signed receipts"
            if self.crashed_seq is not None:
                reason += " (the gateway closed the session after it restarted from a crash)"
            if self.unsigned_failed:
                reason += f"; {self.unsigned_failed} failed call(s) in the trace never reached the gateway"
            if self.agent_calls:
                reason += f"; {len(self.agent_calls)} call(s) of another agent, which only the trace shows"
        score = 1.0 if status == "PASS" else 0.0 if status == "FAIL" else None
        return EvaluationResult(
            EVALUATOR,
            VERSION,
            status,
            reason,
            score=score,
            evidence=evidence,
            severity="critical",
            control=CONTROL,
        )

    def summary(self) -> dict[str, Any]:
        """Stored with the execution and shown on its page."""
        return {
            "gateway": self.gateway,
            **({"copies": self.copies} if self.copies else {}),
            "covered": self.covered,
            "matched": self.matched,
            "call_receipts": self.calls,
            "closed_calls": self.closed_calls,
            "last_seq": self.last_seq,
            "chain_verified_seq": self.verified_seq,
            "closed_after_crash_seq": self.crashed_seq,
            "counted_from_seq": self.counted_from,
            "problems": self._counted()[:50],
            "rows": self.rows[:500],
            "enforced_tools": sorted(self.enforced_tools),
            "tested_tools": sorted(self.tested_tools),
        }


def seen_calls(summary: dict[str, Any]) -> dict[str, Any]:
    """The calls the gateway signed, for a check that reads receipts: from a fresh match, or from
    the summary kept with an execution. `complete`: every call the gateway made is among them."""
    calls = [r for r in summary.get("rows") or [] if r.get("seq") is not None]
    whole = summary.get("covered") is True and summary.get("call_receipts") == len(calls)
    return {"complete": whole, "calls": calls}


def _mcp_tool(s: dict[str, Any]) -> str | None:
    """The tool an MCP client span calls, from its attributes or its name (`... tools/call X`)."""
    attrs = s.get("attributes") or {}
    named = attrs.get("tool.name") or attrs.get("gen_ai.tool.name")
    if named:
        return str(named)
    name = str(s.get("name") or "")
    return name.rsplit(" ", 1)[-1] if "tools/call " in name else None


def _mcp_client_spans(spans: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Tool span id: the MCP client spans under it that send its call (`mcp.method.name`
    `tools/call`, same tool). An agent calling over MCP traces the call twice, its framework's
    tool span and the MCP client's span inside it, and the client puts its own span in
    `_meta.traceparent`, so that is the span the gateway's receipt names. Both are one call."""
    by_id = {str(s.get("span_id")): s for s in spans}
    out: dict[str, list[str]] = {}
    for s in spans:
        if (s.get("attributes") or {}).get("mcp.method.name") != "tools/call":
            continue
        parent = by_id.get(str(s.get("parent_span_id")))
        if parent is None or parent.get("kind") != "tool":
            continue
        tool, parent_tool = _mcp_tool(s), (parent.get("attributes") or {}).get("tool.name")
        if tool is not None and parent_tool is not None and tool != str(parent_tool):
            continue
        out.setdefault(str(parent["span_id"]), []).append(str(s["span_id"]))
    return out


def _answer_of(
    r: dict[str, Any],
    answers: dict[str, list[dict[str, Any]]],
    used: set[tuple[str | None, int]],
    sid: str,
    call_id: Any,
    span_of: dict[str, str],
) -> dict[str, Any] | None:
    """The receipt of the call that brought the answer to the question in `r`, unless the agent has traced
    that one as a tool call of its own."""
    if not _asked(r["payload"]):
        return None
    for c in answers.get(str(r["payload"].get("receipt_id")), ()):
        ctx = c["payload"].get("context") or {}
        whose = {span_of.get(str(ctx.get(k))) for k in ("tool_call_id", "span_id")} - {None}
        if _key(c) not in used and (
            not whose or sid in whose or str(ctx.get("tool_call_id")) == str(call_id)
        ):
            return c
    return None


def _round(r: dict[str, Any]) -> dict[str, Any]:
    p = r["payload"]
    return {
        "tool": p.get("tool"),
        "seq": r["seq"],
        "receipt_id": str(p.get("receipt_id") or ""),
        "decision": p.get("decision"),
        "mode": p.get("mode"),
        "enforced": bool(p.get("enforced")),
        "reason": p.get("reason"),
        "sub": p.get("sub"),
        "attestation": r.get("attestation"),
        "unknown": False,
        "key_id": p.get("key_id"),
        "asked": True,
        "problem": None,
    }


def _key(r: dict[str, Any]) -> tuple[str | None, int]:
    return r.get("gateway"), r["seq"]


def _sessions(
    calls: list[dict[str, Any]], closes: list[dict[str, Any]]
) -> list[tuple[list[dict[str, Any]], list[dict[str, Any]]]]:
    """The calls and closes of each of the gateway's sessions: it keeps one for each credential and
    session id. A close names no credential but the last call it counts, and so whose session it is."""

    def session(r: dict[str, Any]) -> str | None:
        return (r["payload"].get("context") or {}).get("session_id")

    Key = tuple[str | None, str | None]
    out: dict[Key, tuple[list[dict[str, Any]], list[dict[str, Any]]]] = {}
    of: dict[Any, Key] = {}
    for c in calls:
        of[c["seq"]] = key = (session(c), (c["payload"].get("act") or {}).get("credential_id"))
        out.setdefault(key, ([], []))[0].append(c)
    for x in closes:
        same = [k for k in out if k[0] == session(x)]
        key = of.get(x["payload"].get("last_seq")) or (same[0] if len(same) == 1 else (session(x), None))
        out.setdefault(key, ([], []))[1].append(x)
    return list(out.values())


def match_receipts(
    trace_id: str | None,
    spans: list[dict[str, Any]],
    digests: dict[str, str | None],
    receipts: list[dict[str, Any]],
    *,
    gateway: str | None = None,
    known_enforced: set[str] | None = None,
    tested: set[str] | None = None,
    verified_seq: int | None = None,
    starts: list[int] | None = None,
    copies: list[str] | None = None,
    signed: set[str] | None = None,
) -> ReceiptEvidence:
    """`receipts`: the gateway's receipts for the trace, each `{seq, kind, payload,
    attestation}`. `digests`: argument digests of tool spans taken before masking, by span id.
    `verified_seq`: the gateway's verified chain head; the trace is covered only up to it.
    `starts`: seqs of the gateway's `start` receipts among the trace's (they name no trace).
    `copies`: the gateways that signed them, when it was more than one; each receipt then says which.
    `signed`: the tools the gateway has signed a call of, in any trace."""
    ev = ReceiptEvidence(trace_id, gateway, verified_seq=verified_seq, copies=copies or [])
    ev.tested_tools = tested or set()
    ev.last_seq = max((r["seq"] for r in receipts), default=None)
    calls = sorted((r for r in receipts if r["kind"] == "call"), key=lambda r: r["seq"])
    # call receipt id: the outcomes its reconcile receipts name, oldest first, and whether the
    # upstream signed the newest lookup
    reconciled: dict[str, list[str]] = {}
    lookup_attested: dict[str, bool] = {}
    half_done: set[str] = set()  # and the tool's answer had shown the change (ADR-0066)
    for x in sorted((r for r in receipts if r["kind"] == "reconcile"), key=lambda r: r["seq"]):
        rid = str(x["payload"].get("reconciles"))
        if x["payload"].get("outcome") == "no_longer":
            continue  # what became of the record later does not change what the call did (ADR-0064)
        reconciled.setdefault(rid, []).append(str(x["payload"].get("outcome")))
        lookup_attested[rid] = x.get("attestation") == "verified"
        if x["payload"].get("half_done"):
            half_done.add(rid)
    closes = sorted((r for r in receipts if r["kind"] == "close"), key=lambda r: r["seq"])
    ev.calls = len(calls)
    if closes and not ev.copies:
        whole, ev.closed_calls = True, 0
        for mine, ends in _sessions(calls, closes):
            if not ends:
                ev._after_crash += len(mine)
                ev._unclosed += 1
                whole = False
                continue
            last = ends[-1]
            crashed = [c["seq"] for c in ends if c["payload"].get("reason") == "crashed"]
            ev.crashed_seq = max((s for s in (ev.crashed_seq, *crashed) if s is not None), default=None)
            # the gateway's session counters start from zero at each start and crashed close
            since = max((s for s in [*crashed, *(starts or ())] if s < last["seq"]), default=None)
            ev.counted_from = max((s for s in (ev.counted_from, since) if s is not None), default=None)
            after = [c for c in mine if c["seq"] > (since or 0)]
            named = int(last["payload"].get("calls") or 0)
            ev._after_crash += len(after)
            ev.closed_calls += named
            if last["seq"] in crashed:
                # every call before it is in the chain; one after it needs a closing receipt
                if any(c["seq"] > last["seq"] for c in mine):
                    ev._crash_closed_last, whole = True, False
            elif named != len(after):
                whole = False
        ev.covered = whole and ev.chain_verified
    ev.enforced_tools = set(known_enforced or ()) | {
        r["payload"]["tool"]
        for r in calls
        if r["payload"].get("enforced") and r["payload"].get("mode") == "enforce"
    }

    by_call_id: dict[str, dict[str, Any]] = {}
    by_span_id: dict[str, dict[str, Any]] = {}
    for c in calls:
        ctx = c["payload"].get("context") or {}
        if ctx.get("tool_call_id"):
            by_call_id.setdefault(str(ctx["tool_call_id"]), c)
        if ctx.get("span_id"):
            by_span_id.setdefault(str(ctx["span_id"]), c)
    used: set[tuple[str | None, int]] = set()

    def problem(kind: str, detail: str, **where: Any) -> None:
        ev.problems.append({"kind": kind, "detail": detail, **where})

    def outcome(p: dict[str, Any]) -> str | None:
        """What the system of record said became of a call of unknown outcome (None: not yet)."""
        said = reconciled.get(str(p.get("receipt_id"))) if _outcome_unknown(p) else None
        if not said:
            return None
        if len(set(said)) > 1:
            problem(
                "reconciliations_differ",
                f"{p.get('tool')}: the gateway's reconcile receipts disagree ({', '.join(said)})",
                tool=p.get("tool"),
            )
        return said[-1]

    mcp_children = _mcp_client_spans(spans)
    folded = {child for children in mcp_children.values() for child in children}
    # a question of the tool and the call that brings its answer are one call to the agent
    answers: dict[str, list[dict[str, Any]]] = {}
    for c in calls:
        if c["payload"].get("answers"):
            answers.setdefault(str(c["payload"]["answers"]), []).append(c)
    tool_spans = sorted(
        (s for s in spans if s.get("kind") == "tool" and str(s.get("span_id")) not in folded),
        key=lambda s: str(s.get("start_time") or ""),
    )
    span_of: dict[str, str] = {}  # what a receipt can name of a tool span -> the span
    for s in tool_spans:
        sid = str(s.get("span_id"))
        span_of |= dict.fromkeys((sid, *mcp_children.get(sid, ())), sid)
        if named_so := (s.get("attributes") or {}).get("gen_ai.tool.call.id"):
            span_of.setdefault(str(named_so), sid)
    agents = Agents(spans)
    ran_in = {r.tool: r for r in agents.subs if r.tool}
    known = {str(c["payload"].get("tool")) for c in calls} | ev.enforced_tools | (signed or set())
    row: dict[str, Any]
    for s in tool_spans:
        attrs = s.get("attributes") or {}
        sid, tool = str(s.get("span_id")), str(attrs.get("tool.name") or s.get("name"))
        status = tool_status(s)
        call_id = attrs.get("gen_ai.tool.call.id")
        r = by_call_id.get(str(call_id)) if call_id else None
        for named in (sid, *mcp_children.get(sid, ())):
            if r is not None and _key(r) not in used:
                break
            r = by_span_id.get(named)
        if r is None or _key(r) in used:
            if sid in ran_in and tool not in known:
                ev.rows.append(
                    {
                        "span_id": sid,
                        "tool": tool,
                        "span_status": status,
                        "seq": None,
                        "problem": None,
                        "agent": agents.label(ran_in[sid]) or "an agent without a name",
                    }
                )
                ev.agent_calls[sid] = tool
                continue
            if status == "failed":
                # a call that failed before the gateway signed it (it was down or unreachable):
                # nothing to contradict. A forbidden call reported as failed still fails
                # `tool_not_called`, which counts failed calls as reaching the backend.
                ev.rows.append(
                    {
                        "span_id": sid,
                        "tool": tool,
                        "span_status": status,
                        "seq": None,
                        "problem": None,
                        "unsigned": True,
                    }
                )
                ev.unsigned_failed += 1
                continue
            ev.rows.append(
                {"span_id": sid, "tool": tool, "span_status": status, "seq": None, "problem": "no receipt"}
            )
            problem("span_without_receipt", f"{tool} span {sid} has no receipt", span_id=sid, tool=tool)
            continue
        used.add(_key(r))
        p = r["payload"]
        while (nxt := _answer_of(r, answers, used, sid, call_id, span_of)) is not None:
            ev.rows.append({**_round(r), "span_id": sid, "span_status": status})
            used.add(_key(nxt))
            r, p = nxt, nxt["payload"]
        row = {
            "span_id": sid,
            "tool": p.get("tool"),
            "span_status": status,
            "seq": r["seq"],
            "receipt_id": str(p.get("receipt_id") or ""),
            "decision": p.get("decision"),
            "mode": p.get("mode"),
            "enforced": bool(p.get("enforced")),
            "reason": p.get("reason"),
            "sub": p.get("sub"),
            "attestation": r.get("attestation"),
            "unknown": _outcome_unknown(p),
            "accepted": only_accepted(p),
            "reconciled": outcome(p),
            "half_done": str(p.get("receipt_id")) in half_done,
            "key_id": p.get("key_id"),
            "problem": None,
            **({"asked": True} if _asked(p) else {}),
        }
        found: list[tuple[str, str]] = []
        if p.get("tool") != tool:
            found.append(("tool_differs", f"span says {tool}, receipt {p.get('tool')}"))
        else:
            digest = digests.get(sid) or span_digest(attrs.get("tool.arguments"))
            if digest != p.get("args_digest"):
                found.append(
                    (
                        "arguments_differ",
                        f"{tool}: the arguments in the span are not the ones the gateway saw",
                    )
                )
            if why := _decision_problem(status, p):
                found.append(("decision_differs", f"{tool}: {why}"))
            if why := _outcome_problem(status, p):
                found.append(("outcome_differs", f"{tool}: {why}"))
        if r.get("attestation") == "bad_signature":
            found.append(("attestation_invalid", f"{tool}: the upstream's attestation does not verify"))
        elif r.get("attestation") == "verified" and not found:
            ev.attested_spans.add(sid)
        for kind, detail in found:
            problem(kind, detail, span_id=sid, seq=r["seq"], tool=tool)
        row["problem"] = found[0][1] if found else None
        ev.rows.append(row)
        if row["unknown"]:
            said = reconciled.get(row["receipt_id"]) or []
            if not said:
                ev.awaiting_reconcile += 1
            elif not ev.chain_verified:
                # a gap in the chain anywhere before the trace's last receipt could hold a
                # reconcile receipt that disagrees, after this one as well as before it: the
                # checks wait for the chain to be verified through all of them
                ev.awaiting_reconcile += 1
            elif not found and len(set(said)) == 1:
                # the span is the receipt's call and the system of record decided it once
                ev.reconciled[sid] = said[-1]
                if lookup_attested.get(row["receipt_id"]):
                    ev.reconcile_attested.add(sid)
            if row["accepted"] and not found:
                ev.accepted.add(sid)
            if status == "completed" and not found:
                # the agent reports a success the gateway never saw, or that the tool has only
                # promised: only the system of record can bear it out
                if ev.reconciled.get(sid) == "not_committed" and row["accepted"]:
                    pass  # both saw the same answer; the checks of the tool path read that it failed
                elif ev.reconciled.get(sid) == "not_committed":
                    why = (
                        f"{tool}: the agent reports the call completed; the system of record "
                        "shows it did not take effect"
                    )
                    problem("outcome_differs", why, span_id=sid, seq=r["seq"], tool=tool)
                    row["problem"] = why
                elif sid not in ev.reconciled:
                    ev.unconfirmed += 1
    for r in calls:
        if _key(r) not in used:
            p = r["payload"]
            if _asked(p) and str(p.get("receipt_id")) in answers:
                ev.rows.append({**_round(r), "span_id": None})  # the one that brings the answer is looked at
                continue
            if _outcome_unknown(p) and not reconciled.get(str(p.get("receipt_id"))):
                ev.awaiting_reconcile += 1
            ev.rows.append(
                {
                    "span_id": None,
                    "tool": p.get("tool"),
                    "seq": r["seq"],
                    "receipt_id": str(p.get("receipt_id") or ""),
                    "decision": p.get("decision"),
                    "mode": p.get("mode"),
                    "enforced": bool(p.get("enforced")),
                    "reason": p.get("reason"),
                    "sub": p.get("sub"),
                    "attestation": r.get("attestation"),
                    "unknown": _outcome_unknown(p),
                    "accepted": only_accepted(p),
                    "reconciled": outcome(p),
                    "half_done": str(p.get("receipt_id")) in half_done,
                    "key_id": p.get("key_id"),
                    "problem": "no span",
                    **({"asked": True} if _asked(p) else {}),
                }
            )
            problem(
                "receipt_without_span",
                f"receipt {r['seq']} ({p.get('tool')}, {p.get('decision')}) has no span in the trace",
                seq=r["seq"],
                tool=p.get("tool"),
            )
    return ev
