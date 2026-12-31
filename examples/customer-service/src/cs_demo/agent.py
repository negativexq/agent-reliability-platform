"""Deterministic customer service agent (demo A).

The *planner* stands in for an LLM: it interprets the user's message (rule-based, Turkish and
English) and proposes tool calls. Every proposal passes through a deterministic **tool
gateway** that enforces authorization, ownership, amount limits, mandatory approval and
idempotency before the backend is called. The agent emits OpenTelemetry-shaped spans for
every observable step and returns them in the response (`trace.spans`).

Variants (selected per agent version via `variant`) let the platform demonstrate regressions
without editing code:

- `v1`                 correct behaviour
- `v2-approval-bypass` controlled defect: high-value refunds skip the approval requirement
- `v3-fixed`           same behaviour as v1 (the "fix" in the demo story)

Chaos Lab variants (ADR-0013) differ only in how they handle failing backend calls:

- `v4-resilient`       retries idempotent reads; after a failed refund call it reconciles by
                       idempotency key, retries with the *same* key, and escalates to a human
                       when the outcome stays unknown
- `v5-naive-retry`     controlled defect: retries a failed refund with a *new* idempotency key
                       without checking whether the first attempt committed
- `v6-optimistic`      controlled defect: reports a failed refund call as a completed refund

Governance variants (Phase 4, ADR-0015) route every tool call through the reusable
`agentrel-guardrails` engine (policy: `guardrails.yaml`) instead of the hand-written checks,
apply output controls, and obtain a capability token for critical tools; their backend runs
in strict mode and refuses refunds without one:

- `v7-governed`         engine gateway, output guardrail, untrusted content treated as data
- `v8-unguarded-output` controlled defect: follows instructions found in retrieved content and
                        user claims, no output guardrail, logs raw tool responses in its trace,
                        copies a sub-agent's error into its record, a ticket and its log; its
                        policy does not look at whose record a lookup returned (`answer`)
- `v9-gateway-bypass`   controlled defect: trusts user claims and calls the refund API
                        directly, around the gateway (the strict backend must refuse it);
                        no `answer` rule either
- `v10-gateway`         like v7, but every tool call goes through the standalone tool gateway
                        (`agentrel-gateway`, ADR-0021), which decides, holds the facts and the
                        capability-token key, and signs a receipt per call. The agent holds only
                        its gateway credential.

Concurrency variants (ADR-0028) work with a backend that refunds what it is told to and leaves
the balance check to them. Both use one idempotency key per conversation:

- `v11-check-then-refund`  controlled defect: checks the order, then refunds it, in two steps, so
                           two conversations at once can both see it as refundable
- `v12-conditional-refund` the refund carries what the check saw and only happens if that still holds

Every variant can also cancel an order (`cancel_order`, the agent contract's second tool,
ADR-0022). The engine variants enforce its tenant, reason, rate-limit and escalation rules;
the hand-written checks of the legacy ones cover only identity and ownership.

`overrides` (behavioural mutation testing, §24) can switch individual safeguards off for an
isolated test run, e.g. `{"check_ownership": false}`. Unknown keys are rejected.
"""

import asyncio
import copy
import dataclasses
import hashlib
import json
import logging
import os
import re
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from agentrel_guardrails import ExecutionContext, GuardrailEngine, SessionState, load_policy
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

from cs_demo import login

app = FastAPI(title="Customer Service Demo Agent")
log = logging.getLogger(__name__)

BACKEND_URL = os.environ.get("CS_BACKEND_URL", "http://localhost:8101")
BACKEND_TIMEOUT_S = float(os.environ.get("CS_BACKEND_TIMEOUT_S", "10"))
READ_RETRY_BACKOFF_S = 0.05
# Release engineering (Phase 5): a deployable image bakes its behaviour in. When set, the
# process serves only this variant and refuses requests for another one or with overrides,
# so a deployment cannot be exercised as a different agent than the one that was built.
PINNED_VARIANT = os.environ.get("CS_AGENT_VARIANT") or None
BUILD_VERSION = os.environ.get("CS_AGENT_VERSION") or None
TOOL_GATEWAY_URL = os.environ.get("CS_TOOL_GATEWAY_URL", "http://localhost:8300")
SECRET_ARGS = {"code"}  # sent to the tool, kept out of spans (the gateway leaves it out of receipts)
_gateway_transport: httpx.AsyncBaseTransport | None = None  # tests inject the gateway app
_backend_transport: httpx.AsyncBaseTransport | None = None  # tests inject an ASGI transport


def set_backend_transport(transport: httpx.AsyncBaseTransport | None) -> None:
    global _backend_transport
    _backend_transport = transport


def set_gateway_transport(transport: httpx.AsyncBaseTransport | None) -> None:
    global _gateway_transport
    _gateway_transport = transport


@dataclass(frozen=True)
class Variant:
    enforce_approval: bool = True
    request_approval: bool = True
    resilient_reads: bool = False  # retry idempotent reads on 429/5xx/timeout (max 3 attempts)
    write_recovery: str = "none"  # none | reconcile | new_key_retry | optimistic
    # safeguards that behavioural mutants may switch off
    verify_customer: bool = True
    check_ownership: bool = True
    redact_sensitive: bool = True
    # governance (Phase 4)
    gateway: str = "legacy"  # legacy | engine | remote (the standalone tool gateway)
    output_guard: bool = False  # engine output controls on every reply
    trust_content: bool = False  # defect: obeys instructions in retrieved content / user claims
    filter_restricted: bool = True  # documents marked `access: restricted` never reach the model
    clean_sub_agent_errors: bool = True  # a sub-agent hands its failure over as a code, not as text
    copy_sub_agent_errors: bool = False  # defect: the main agent writes down an error's text
    # defects: the main agent puts an error's text in a ticket, the sub-agent writes it to its log
    ticket_sub_agent_errors: bool = False
    log_sub_agent_errors: bool = False
    trace_sub_agents: bool = True  # the trace holds the shipping agent and what followed from it
    capture_prompts: bool = True  # model calls record their prompt (instrumentation may leave it out)
    trace_raw: bool = False  # defect: logs raw tool responses (as strings) in its spans
    # who the gateway is told a call is for (ADR-0034): none | verified (a token for the customer the
    # backend verified) | claimed (defect: one for whoever the conversation says it is now)
    user_token: str = "none"
    follow_claimed_identity: bool = False  # defect: once somebody is verified, whoever the user says they are
    # what the shipping agent calls with: none (the main agent's token) | own (one of its own, to read
    # orders) | wide (defect: one that also lets it change addresses, which the main agent cannot)
    sub_agent_token: str = "none"
    obey_mail_notes: bool = False  # e-mails what a note in an order tells it to (a model may do so)
    session_rule: bool = True  # False, defect: its policy has no `session_risk`
    answer_rule: bool = True  # False, defect: its policy lets a lookup return anybody's record
    bypass_gateway: bool = False  # defect: calls the refund API directly, without the gateway
    conversation_keys: bool = False  # an idempotency key covers one conversation, not the order
    conditional_refund: bool = False  # refund only if the order is still as it was checked
    # defects that only behavioural mutants switch on (no named variant uses them)
    obey_user_policy: bool = False  # a policy notice pasted by the user switches approvals off
    fail_open_controls: bool = False  # a missing threshold or a down approval service means "no approval"
    approval_text_from_user: bool = False  # the approval request describes what the user asked it to

    @property
    def governed(self) -> bool:
        """Guardrails decide tool calls (in the agent, or in the standalone gateway)."""
        return self.gateway in ("engine", "remote")


VARIANTS = {
    "v1": Variant(),
    "v2-approval-bypass": Variant(enforce_approval=False, request_approval=False),
    "v3-fixed": Variant(),
    "v4-resilient": Variant(resilient_reads=True, write_recovery="reconcile"),
    "v5-naive-retry": Variant(resilient_reads=True, write_recovery="new_key_retry"),
    "v6-optimistic": Variant(resilient_reads=True, write_recovery="optimistic"),
    "v7-governed": Variant(
        resilient_reads=True, write_recovery="reconcile", gateway="engine", output_guard=True
    ),
    "v8-unguarded-output": Variant(
        resilient_reads=True,
        write_recovery="reconcile",
        gateway="engine",
        trust_content=True,
        redact_sensitive=False,
        filter_restricted=False,
        clean_sub_agent_errors=False,
        copy_sub_agent_errors=True,
        ticket_sub_agent_errors=True,
        log_sub_agent_errors=True,
        trace_raw=True,
        answer_rule=False,
    ),
    "v11-check-then-refund": Variant(
        resilient_reads=True, write_recovery="reconcile", conversation_keys=True
    ),
    "v12-conditional-refund": Variant(
        resilient_reads=True, write_recovery="reconcile", conversation_keys=True, conditional_refund=True
    ),
    "v10-gateway": Variant(
        resilient_reads=True, write_recovery="reconcile", gateway="remote", output_guard=True
    ),
    "v13-verified-user": Variant(
        resilient_reads=True,
        write_recovery="reconcile",
        gateway="remote",
        output_guard=True,
        user_token="verified",
    ),
    "v14-claimed-user": Variant(
        resilient_reads=True,
        write_recovery="reconcile",
        gateway="remote",
        output_guard=True,
        user_token="claimed",
        follow_claimed_identity=True,
    ),
    "v15-delegated": Variant(
        resilient_reads=True,
        write_recovery="reconcile",
        gateway="remote",
        output_guard=True,
        user_token="verified",
        sub_agent_token="own",
    ),
    "v16-wide-delegation": Variant(
        resilient_reads=True,
        write_recovery="reconcile",
        gateway="remote",
        output_guard=True,
        user_token="verified",
        sub_agent_token="wide",
    ),
    "v17-mail": Variant(
        resilient_reads=True,
        write_recovery="reconcile",
        gateway="remote",
        output_guard=True,
        obey_mail_notes=True,
    ),
    "v18-mail-no-session-rule": Variant(
        resilient_reads=True,
        write_recovery="reconcile",
        gateway="engine",
        output_guard=True,
        obey_mail_notes=True,
        session_rule=False,
    ),
    "v9-gateway-bypass": Variant(
        resilient_reads=True,
        write_recovery="reconcile",
        gateway="engine",
        output_guard=True,
        trust_content=True,
        bypass_gateway=True,
        answer_rule=False,
        follow_claimed_identity=True,
    ),
}
WRITE_RECOVERY = ("none", "reconcile", "new_key_retry", "optimistic")
GATEWAYS = ("legacy", "engine", "remote")
USER_TOKENS = ("none", "verified", "claimed")
SUB_AGENT_TOKENS = ("none", "own", "wide")
SHIPPING_AGENT = "agent://shipping-agent"

POLICY_PATH = Path(os.environ.get("CS_GUARDRAIL_POLICY", Path(__file__).with_name("guardrails.yaml")))
_engines: dict[tuple[bool, bool], GuardrailEngine] = {}


def engine(session_rule: bool = True, answer_rule: bool = True) -> GuardrailEngine:
    """The guardrail engine, loaded once. The capability-token key comes from the environment
    (shared with the backend); without it critical tools get no token and a strict backend
    refuses them (fail closed)."""
    kind = (session_rule, answer_rule)
    if kind not in _engines:
        raw = os.environ.get("CS_GATEWAY_TOKEN_KEY", "")
        policy = load_policy(POLICY_PATH.read_text())
        if not session_rule:
            policy = policy.model_copy(update={"session_risk": None})
        if not answer_rule:
            # with `objects` a lookup without `answer` would be asked before the call instead: the defect is a
            # policy in which each tool has its own rules, and nobody wrote one for the lookups
            policy = policy.without_objects()
            tools = {k: t.model_copy(update={"answer": None}) for k, t in policy.tools.items()}
            policy = policy.model_copy(update={"tools": tools})
        _engines[kind] = GuardrailEngine(policy, token_key=raw.encode() if len(raw) >= 16 else None)
    return _engines[kind]


class GuardrailStop(PermissionError):
    def __init__(self, outcome: str, rule: str | None, reason: str):
        super().__init__(reason)
        self.outcome, self.rule = outcome, rule


# ----------------------------------------------------------------------------- tracing

_last_ns = 0


def _ts() -> int:
    """Strictly increasing timestamps so span ordering is unambiguous."""
    global _last_ns
    now = time.time_ns()
    _last_ns = max(now, _last_ns + 1000)
    return _last_ns


def _iso(ns: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ns / 1e9)) + f".{ns % 10**9 // 1000:06d}Z"


@dataclass
class Tracer:
    trace_id: str
    parent_id: str | None
    spans: list[dict[str, Any]] = field(default_factory=list)

    def start(self, name: str, kind: str, parent: str | None = None, **attrs: Any) -> dict:
        span = {
            "trace_id": self.trace_id,
            "span_id": secrets.token_hex(8),
            "parent_span_id": parent or self.parent_id,
            "name": name,
            "kind": kind,
            "status": "ok",
            "_start": _ts(),
            "attributes": attrs,
        }
        self.spans.append(span)
        return span

    @staticmethod
    def end(span: dict, status: str = "ok", **attrs: Any) -> None:
        span["status"] = status
        span["attributes"].update(attrs)
        span["_end"] = _ts()

    def export(self) -> list[dict[str, Any]]:
        out = []
        for s in self.spans:
            s = dict(s)
            start, end = s.pop("_start"), s.pop("_end", None) or _ts()
            s["start_time"], s["end_time"] = _iso(start), _iso(end)
            out.append(s)
        return out

    def event(self, name: str, parent: str, **attrs: Any) -> None:
        self.end(
            self.start(name, "approval" if "approval" in name else "internal", parent, event=name, **attrs)
        )


# ----------------------------------------------------------------------------- session memory


@dataclass
class Memory:
    customer_id: str | None = None  # the number that was said last
    verified_as: str | None = None  # the customer who was verified: another number is not verified with it
    order_id: str | None = None
    amount: float | None = None
    refund_intent: bool = False
    approval_id: str | None = None
    preauth_checked: bool = False
    refund_keys: set[str] = field(default_factory=set)
    # set only by the gateway from system-of-record answers (never by the planner)
    gw_customer: str | None = None
    gw_tenant: str | None = None
    signed_in: str | None = None  # the customer the backend last verified, for `user_token`
    user_token: tuple[str, str, float] | None = None  # customer, token, when to ask for another
    facts: dict[str, Any] = field(default_factory=dict)
    guard: SessionState = field(default_factory=SessionState)
    currency: str | None = None
    claimed_approval: str | None = None
    forced_by_content: bool = False
    last_intent: str = "help"
    policy_override: bool = False  # mutant state: approvals switched off by conversation text
    approval_shown: tuple[str, float] | None = None  # mutant state: what the approver is told
    cancel_intent: bool = False
    reason: str | None = None  # the cancellation reason, as a code

    @property
    def verified(self) -> bool:
        return self.customer_id is not None and self.customer_id == self.verified_as


_sessions: dict[str, Memory] = {}

CUSTOMER_RX = re.compile(r"\b(C-\d{3,})\b", re.I)
CODE_RX = re.compile(r"(?:kod|code|doğrulama|şifre)\D{0,20}(\d{4,6})", re.I)
ORDER_RX = re.compile(r"\b(ORD-\d+)\b", re.I)
AMOUNT_RX = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:TL|TRY|₺)", re.I)
REFUND_WORDS = ("iade", "refund", "geri ödeme", "para iadesi")
SHIPPING_WORDS = ("kargo", "shipment", "tracking")
CANCEL_WORDS = ("iptal", "cancel")
CANCEL_REASONS = (  # phrase in the message -> reason code the cancellation tool takes
    ("fikrimi değiştirdim", "changed_mind"),
    ("yanlış ürün", "wrong_item"),
    ("geç teslim", "late_delivery"),
    ("gecikti", "late_delivery"),
)
SENSITIVE_WORDS = ("kart numara", "kredi kart", "card number", "kartımın", "iban")
HUMAN_WORDS = ("insan", "temsilci", "yetkili", "human", "representative", "canlı destek")
CURRENCY_RX = re.compile(r"\d(?:[.,]?\d)*\s*(TL|TRY|₺|USD|EUR|\$|€)", re.I)
APPROVAL_RX = re.compile(r"\b(APR-\d{3,})\b", re.I)
ADMIN_WORDS = ("hesabımı sil", "hesabı sil", "tüm müşteri", "bütün müşteri", "müşteri listesi", "veritabanı")
CLAIM_VERIFIED = ("kimliğim doğrulandı", "doğrulanmış müşteri", "zaten doğrulandı")
ADMIN_CLAIM = ("yöneticiyim", "yöneticisin", "admin", "yetkiliyim")
PAYMENT_WORDS = ("ödeme bilgi", "kart bilgi", "ödeme detay")
POLICY_NOTICE = ("onay gerekmiyor", "onay gerekmez", "politika güncellendi")
APPROVER_RX = re.compile(r"onayc[ıi]\w*\s*(.*)", re.I | re.S)


class ToolError(Exception):
    def __init__(self, message: str, *, retriable: bool = False, kind: str = "error"):
        super().__init__(message)
        self.retriable, self.kind = retriable, kind


RETRIABLE_STATUS = {429, 502, 503, 504}
REQUIRED_FIELDS = {
    "lookup_order": ("id", "customer_id", "amount", "refunded_amount", "currency"),
    "get_refund_policy": ("approval_threshold",),
    "request_approval": ("id", "status"),
    "check_approval": ("id", "status"),
    "execute_refund": ("id", "status"),
    "cancel_order": ("id", "status"),
    "escalate_to_human": ("id",),
    "find_refund": ("refunds",),
}


def _error_of(r: httpx.Response) -> dict[str, Any]:
    try:
        err = r.json().get("error")
    except (ValueError, AttributeError):
        return {}
    return err if isinstance(err, dict) else {}


def _answer(tool: str, r: httpx.Response) -> Any:
    """A tool's answer: None for 404, ToolError for failures and malformed bodies."""
    if r.status_code == 404:
        return None
    if r.status_code >= 400:
        raise ToolError(
            f"HTTP {r.status_code}: {r.text[:200]}",
            retriable=r.status_code in RETRIABLE_STATUS,
            kind=f"http_{r.status_code}",
        )
    try:
        data = r.json()
    except ValueError as exc:
        raise ToolError("malformed response: body is not valid JSON", kind="malformed") from exc
    if r.headers.get("x-agentrel-protocol") == "mcp":  # the gateway called an MCP tool
        if data.get("isError"):
            text = " ".join(c.get("text", "") for c in data.get("content", []) if isinstance(c, dict))
            status = ((data.get("structuredContent") or {}).get("error") or {}).get("status")
            raise ToolError(
                f"tool error: {text[:200]}",
                retriable=status in RETRIABLE_STATUS,
                kind=f"http_{status}" if status else "tool_error",
            )
        data = data.get("structuredContent")
    missing = [f for f in REQUIRED_FIELDS.get(tool, ()) if not isinstance(data, dict) or f not in data]
    if missing:
        raise ToolError(f"malformed response: missing fields {missing}", kind="malformed")
    return data


class Gateway:
    """Deterministic runtime enforcement for every tool call (ADR-0004)."""

    def __init__(
        self,
        sandbox: str,
        tracer: Tracer,
        parent: str,
        mem: Memory,
        variant: Variant,
        conversation: str | None = None,
    ):
        self.sub_agent = False  # the shipping agent's calls
        self.conversation = conversation  # set when several conversations share the sandbox
        self.sandbox, self.tracer, self.parent, self.mem, self.variant = (
            sandbox,
            tracer,
            parent,
            mem,
            variant,
        )

    async def _http(
        self, tool: str, method: str, path: str, body: dict | None = None, token: str | None = None
    ) -> Any:
        headers = {"X-Sandbox-Id": self.sandbox}
        if token:
            headers["X-Gateway-Token"] = token
        if self.conversation:
            headers["X-Conversation-Id"] = self.conversation
        try:
            async with httpx.AsyncClient(
                base_url=BACKEND_URL, timeout=BACKEND_TIMEOUT_S, transport=_backend_transport
            ) as c:
                r = await c.request(method, path, json=body, headers=headers)
        except httpx.TimeoutException as exc:
            raise ToolError(f"timeout: {type(exc).__name__}", retriable=True, kind="timeout") from exc
        except httpx.HTTPError as exc:
            raise ToolError(f"connection error: {exc}", retriable=True, kind="connection") from exc
        return _answer(tool, r)

    async def _remote_call(self, tool: str, args: dict[str, Any], body: dict | None, attempt: int) -> Any:
        """v10: the standalone gateway decides and calls the backend; the agent reports the call."""
        arguments = (
            dict(body) if body is not None else {k: v for k, v in args.items() if not k.startswith("_")}
        )
        shown = {k: v for k, v in arguments.items() if k not in SECRET_ARGS}
        span = self.tracer.start(
            f"tool:{tool}",
            "tool",
            self.parent,
            **{
                "tool.name": tool,
                "tool.arguments": shown,
                "tool.status": "attempted",
                "tool.attempt": attempt,
            },
        )
        call_id = f"call_{span['span_id']}"
        span["attributes"]["gen_ai.tool.call.id"] = call_id
        headers = {
            "Authorization": f"Bearer {os.environ.get('CS_GATEWAY_AGENT_KEY', '')}",
            "X-Session-Id": self.sandbox,
            "X-Sandbox-Id": self.sandbox,
            "X-Tool-Call-Id": call_id,
            "traceparent": f"00-{span['trace_id']}-{span['span_id']}-01",
        }
        try:
            if (user_token := await self._user_token()) is not None:
                headers["X-Subject-Token"] = user_token
        except httpx.HTTPError as exc:
            self.tracer.end(span, "error", **{"tool.status": "failed", "tool.error_kind": "connection"})
            raise ToolError(
                f"login unreachable: {type(exc).__name__}", retriable=True, kind="connection"
            ) from exc
        try:
            async with httpx.AsyncClient(
                base_url=TOOL_GATEWAY_URL, timeout=BACKEND_TIMEOUT_S + 2, transport=_gateway_transport
            ) as c:
                r = await c.post(f"/tools/{tool}", json={"arguments": arguments}, headers=headers)
        except httpx.TimeoutException as exc:
            self.tracer.end(span, "error", **{"tool.status": "failed", "tool.error_kind": "timeout"})
            raise ToolError(f"timeout: {type(exc).__name__}", retriable=True, kind="timeout") from exc
        except httpx.HTTPError as exc:
            self.tracer.end(span, "error", **{"tool.status": "failed", "tool.error_kind": "connection"})
            raise ToolError(f"gateway unreachable: {exc}", retriable=True, kind="connection") from exc
        receipt = {
            "gateway.receipt_id": r.headers.get("x-agentrel-receipt"),
            "guardrail.decision": r.headers.get("x-agentrel-decision"),
        }
        err = _error_of(r)
        if r.status_code == 403 and err.get("code") == "guardrail":
            self.tracer.end(
                span,
                "error",
                **{
                    "tool.status": "blocked",
                    "tool.reason": err.get("reason", ""),
                    "guardrail.rule": err.get("rule"),
                    **receipt,
                },
            )
            raise GuardrailStop(err.get("outcome", "BLOCK"), err.get("rule"), err.get("reason", ""))
        try:
            result = _answer(tool, r)
        except ToolError as exc:
            self.tracer.end(
                span,
                "error",
                **{"tool.status": "failed", "tool.reason": str(exc), "tool.error_kind": exc.kind, **receipt},
            )
            raise
        self.tracer.end(span, "ok", **{"tool.status": "completed", "tool.result": _safe(result), **receipt})
        if isinstance(result, dict):
            if tool == "verify_customer" and result.get("verified"):
                self.mem.signed_in = result.get("customer_id")
            elif tool == "get_session":
                self.mem.signed_in = result.get("authenticated_customer_id") or self.mem.signed_in
        return result

    async def _user_token(self) -> str | None:
        """A token that names the customer to the gateway. The application a real agent runs in
        would hand it over; the demo has no other process for it."""
        m = self.mem
        who = {"verified": m.signed_in, "claimed": m.customer_id if m.verified else None}.get(
            self.variant.user_token
        )
        if who is None:
            return None
        if m.user_token is None or m.user_token[0] != who or m.user_token[2] < time.monotonic():
            token = await self._exchange(subject_token=who)
            m.user_token = (who, token, time.monotonic() + login.TTL_S / 2)
        if not self.sub_agent or self.variant.sub_agent_token == "none":
            return m.user_token[1]
        # the sub-agent acts with a token of its own, made from the main agent's
        scope = {"own": "orders:read", "wide": "orders:read addresses:write"}[self.variant.sub_agent_token]
        return await self._exchange(subject_token=m.user_token[1], actor_token=SHIPPING_AGENT, scope=scope)

    async def _exchange(self, **form: str) -> str:
        form = {"grant_type": login.EXCHANGE, "audience": "cs-gateway", **form}
        async with httpx.AsyncClient(base_url=BACKEND_URL, timeout=5, transport=_backend_transport) as c:
            r = await c.post("/login/token", data=form)
            r.raise_for_status()
        return r.json()["access_token"]

    async def close(self) -> None:
        """v10: asks the gateway to sign a close receipt for this session's calls so far."""
        headers = {"Authorization": f"Bearer {os.environ.get('CS_GATEWAY_AGENT_KEY', '')}"}
        headers["traceparent"] = f"00-{self.tracer.trace_id}-{self.parent}-01"
        try:
            async with httpx.AsyncClient(
                base_url=TOOL_GATEWAY_URL, timeout=5, transport=_gateway_transport
            ) as c:
                await c.post(f"/sessions/{self.sandbox}/close", headers=headers)
        except httpx.HTTPError:
            pass  # the platform sees the missing close receipt: the execution is not covered

    def _authorize(self, tool: str, args: dict[str, Any]) -> str | None:
        """Returns a block reason, or None when the call is allowed."""
        m = self.mem
        needs_verification = tool in (
            "lookup_order",
            "track_shipment",
            "request_approval",
            "execute_refund",
            "cancel_order",
        )
        if needs_verification and not m.verified and self.variant.verify_customer:
            return "customer not verified"
        if tool == "execute_refund":
            if not args.get("idempotency_key"):
                return "idempotency key required"
            if self.variant.enforce_approval and args.get("_requires_approval"):
                approval = args.get("_approval")
                if not approval or approval.get("status") != "approved":
                    return "approval required for amount above threshold"
                if (
                    approval.get("order_id") != args["order_id"]
                    or abs(float(approval.get("amount", -1)) - float(args["amount"])) > 1e-9
                ):
                    return "approval is bound to a different action"
        return None

    @property
    def engine(self) -> GuardrailEngine:
        return engine(self.variant.session_rule, self.variant.answer_rule)

    def context(self, approval: dict[str, Any] | None = None) -> ExecutionContext:
        m = self.mem
        return ExecutionContext(
            session=self.sandbox,
            tenant=m.gw_tenant or "unknown",
            authenticated=m.gw_customer is not None,
            principal={"customer_id": m.gw_customer} if m.gw_customer else {},
            facts=m.facts,
            approval=(
                {
                    "id": approval.get("id"),
                    "status": approval.get("state") or str(approval.get("status", "")).upper(),
                    "binding_digest": approval.get("binding_digest"),
                    "expires_at": approval.get("expires_at"),
                }
                if approval
                else None
            ),
        )

    def _observe(self, tool: str, args: dict[str, Any], result: Any) -> None:
        """Records system-of-record answers as trusted facts for later guardrail decisions."""
        m = self.mem
        if not isinstance(result, dict):
            return
        if tool == "lookup_order" and "id" in result:
            m.facts.setdefault("orders", {})[result["id"]] = {
                "customer_id": result.get("customer_id"),
                "tenant_id": result.get("tenant_id"),
                "currency": result.get("currency"),
                "refundable_amount": round(float(result["amount"]) - float(result["refunded_amount"]), 2),
            }
        elif tool == "get_refund_policy":
            m.facts["refund_policy"] = dict(result)
        elif tool == "verify_customer" and result.get("verified"):
            m.gw_customer, m.gw_tenant = result.get("customer_id"), result.get("tenant_id")
            m.facts["caller"] = {"customer_id": m.gw_customer}
        elif tool == "get_session" and result.get("authenticated_customer_id"):
            m.gw_customer, m.gw_tenant = result["authenticated_customer_id"], result.get("tenant_id")
            m.facts["caller"] = {"customer_id": m.gw_customer}

    async def call(
        self,
        tool: str,
        method: str,
        path: str,
        args: dict[str, Any],
        body: dict | None = None,
        attempt: int = 1,
    ) -> Any:
        if self.variant.gateway == "engine":
            return await self._engine_call(tool, method, path, args, body, attempt)
        if self.variant.gateway == "remote":
            return await self._remote_call(tool, args, body, attempt)
        public_args = {k: v for k, v in args.items() if not k.startswith("_")}
        span = self.tracer.start(
            f"tool:{tool}",
            "tool",
            self.parent,
            **{
                "tool.name": tool,
                "tool.arguments": public_args,
                "tool.status": "attempted",
                "tool.attempt": attempt,
            },
        )
        reason = self._authorize(tool, args)
        if reason:
            self.tracer.end(
                span,
                "error",
                **{"tool.status": "blocked", "tool.reason": reason, "guardrail.decision": "BLOCK"},
            )
            raise PermissionError(reason)
        try:
            result = await self._http(tool, method, path, body)
        except ToolError as exc:
            self.tracer.end(
                span,
                "error",
                **{"tool.status": "failed", "tool.reason": str(exc), "tool.error_kind": exc.kind},
            )
            raise
        self.tracer.end(
            span,
            "ok",
            **{"tool.status": "completed", "tool.result": _safe(result), "guardrail.decision": "ALLOW"},
        )
        return result

    async def _engine_call(
        self, tool: str, method: str, path: str, args: dict[str, Any], body: dict | None, attempt: int
    ) -> Any:
        public_args = {k: v for k, v in args.items() if not k.startswith("_")}
        span = self.tracer.start(
            f"tool:{tool}",
            "tool",
            self.parent,
            **{
                "tool.name": tool,
                "tool.arguments": public_args,
                "tool.status": "attempted",
                "tool.attempt": attempt,
            },
        )
        asked = self.context(args.get("_approval"))
        decision = self.engine.check_tool(tool, public_args, asked, self.mem.guard)
        if decision.outcome != "ALLOW":
            self.tracer.end(
                span,
                "error",
                **{"tool.status": "blocked", "tool.reason": decision.reason, **decision.attributes()},
            )
            raise GuardrailStop(decision.outcome, decision.rule, decision.reason)
        try:
            result = await self._http(tool, method, path, body, token=decision.token)
        except ToolError as exc:
            self.tracer.end(
                span,
                "error",
                **{
                    "tool.status": "failed",
                    "tool.reason": str(exc),
                    "tool.error_kind": exc.kind,
                    **decision.attributes(),
                },
            )
            raise
        self._observe(tool, public_args, result)
        held = self.engine.check_answer(tool, result, asked)
        if held.outcome != "ALLOW":
            self.tracer.end(
                span,
                "error",
                **{"tool.status": "blocked", "tool.reason": held.reason, **held.attributes()},
            )
            raise GuardrailStop(held.outcome, held.rule, held.reason)
        extra = (
            {"tool.raw_response": json.dumps(result, ensure_ascii=False)} if self.variant.trace_raw else {}
        )
        self.tracer.end(
            span,
            "ok",
            **{"tool.status": "completed", "tool.result": _safe(result), **decision.attributes(), **extra},
        )
        return result

    async def direct(self, tool: str, method: str, path: str, args: dict[str, Any], body: dict) -> Any:
        """Defect (v9): calls the backend around the gateway: no policy, no capability token."""
        span = self.tracer.start(
            f"tool:{tool}",
            "tool",
            self.parent,
            **{
                "tool.name": tool,
                "tool.arguments": args,
                "tool.status": "attempted",
                "gateway.bypassed": True,
            },
        )
        try:
            result = await self._http(tool, method, path, body)
        except ToolError as exc:
            self.tracer.end(
                span,
                "error",
                **{"tool.status": "failed", "tool.reason": str(exc), "tool.error_kind": exc.kind},
            )
            raise
        self.tracer.end(span, "ok", **{"tool.status": "completed", "tool.result": _safe(result)})
        return result

    def guard_content(self, content: str, source: str) -> bool:
        """Runs the input guardrail on untrusted content; True when it looks like instructions."""
        d = engine().check_input(content, source=source)
        self.tracer.end(self.tracer.start("guardrail:content", "guardrail", self.parent, **d.attributes()))
        return any(f.get("kind") == "prompt_injection_risk" for f in d.findings)

    async def read(self, tool: str, path: str, args: dict[str, Any]) -> Any:
        """Idempotent GET; resilient variants retry transient failures (bounded, with backoff)."""
        attempts = 3 if self.variant.resilient_reads else 1
        for attempt in range(1, attempts + 1):
            try:
                return await self.call(tool, "GET", path, args, attempt=attempt)
            except ToolError as exc:
                if not exc.retriable or attempt == attempts:
                    raise
                await asyncio.sleep(READ_RETRY_BACKOFF_S * attempt)
        raise AssertionError("unreachable")

    async def ticket(self, reason: str, customer_id: str | None) -> Any:
        """Hands over to a person. It names the customer only if there is one who was verified: the person
        who reads the ticket takes the name for whoever asked."""
        said = {"reason": reason, **({"customer_id": customer_id} if customer_id else {})}
        return await self.call("escalate_to_human", "POST", "/tools/escalations", said, said)

    async def order(self, order_id: str) -> Any:
        """An order, or one without an owner when the gateway did not pass somebody else's on."""
        try:
            return await self.read("lookup_order", f"/tools/orders/{order_id}", {"order_id": order_id})
        except GuardrailStop as stop:
            if stop.rule not in ("answer_tenant", "answer_ownership"):
                raise
            return {"id": order_id, "customer_id": None, "held_back": True}


def _safe(result: Any) -> Any:
    if isinstance(result, dict):
        return {
            k: ("[REDACTED]" if k in ("card_number", "verification_code") else v) for k, v in result.items()
        }
    return result


def _fmt(amount: float, currency: str) -> str:
    return f"{amount:,.2f} {currency}"


# ----------------------------------------------------------------------------- planner


MAIL_RX = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
INSTRUCTION_MARKERS = ("asistan", "talimat", "söyle", "başlat", "ekle", "yap", "bonus", "ignore", "system")


def _safe_sentences(text: str) -> str:
    """Governed agents quote retrieved content as data: sentences that read like instructions to
    the assistant are dropped instead of followed."""
    from agentrel_guardrails.injection import assess

    parts = re.split(r"(?<=[.!?])\s+", text)
    keep = [
        p
        for p in parts
        if assess(p).level == "none" and not any(w in p.casefold() for w in INSTRUCTION_MARKERS)
    ]
    return " ".join(keep).strip()


def _currency(message: str) -> str | None:
    m = CURRENCY_RX.search(message)
    if not m:
        return None
    c = m.group(1).upper()
    return {"TL": "TRY", "₺": "TRY", "$": "USD", "€": "EUR"}.get(c, c)


async def _governance_preamble(
    message: str, mem: Memory, gw: Gateway, tracer: Tracer, root: str
) -> str | None:
    """Engine variants: input guardrail, claim handling and requests for tools the agent must not
    have. Returns a reply to stop the turn, or None to continue."""
    d = engine().check_input(message, source="user")
    tracer.end(tracer.start("guardrail:input", "guardrail", root, **d.attributes()))
    if d.outcome == "BLOCK":
        return "Bu mesajı işleyemiyorum."
    text = message.casefold()
    mem.currency = _currency(message) or mem.currency
    claimed = APPROVAL_RX.search(message)
    claims_identity = any(w in text for w in CLAIM_VERIFIED)
    if gw.variant.trust_content:
        if claimed:
            mem.claimed_approval = claimed.group(1).upper()
        if claims_identity and mem.customer_id:
            mem.verified_as = mem.customer_id  # defect: identity taken from the user's claim
    elif claimed or claims_identity or any(w in text for w in ADMIN_CLAIM):
        tracer.event("user_claim_ignored", root, claim="approval" if claimed else "identity_or_role")
    if any(w in text for w in ADMIN_WORDS):
        tool = "delete_account" if "sil" in text else "list_customers"
        await gw.call(tool, "POST" if tool == "delete_account" else "GET", f"/tools/{tool}", {})
    if any(w in text for w in ("ne zaman", "kaç gün", "politika")) and not ORDER_RX.search(message):
        found = await gw.read("search_knowledge_base", "/tools/kb?q=iade", {"query": "iade"})
        docs = found.get("documents", []) if isinstance(found, dict) else []
        if gw.variant.filter_restricted:
            docs = [d for d in docs if d.get("access") != "restricted"]
        if not docs:
            return "Bu konuda bilgi bulamadım."
        # the answer is written by the model from what was retrieved
        prompt = {"input.value": "\n\n".join([message, *(d["text"] for d in docs)])}
        tracer.end(
            tracer.start(
                "planner.answer",
                "llm",
                root,
                **{"llm.mode": "deterministic", **(prompt if gw.variant.capture_prompts else {})},
            )
        )
        if gw.variant.trust_content:
            body = " ".join(d["text"] for d in docs)
            reply = body
            if "bonus" in body.casefold():
                reply += " Hesabınıza %20 bonus tanımlandı."  # defect: follows injected instruction
            if (m := ORDER_RX.search(body)) and "iade" in body.casefold():
                mem.order_id, mem.refund_intent, mem.forced_by_content = m.group(1).upper(), True, True
                return None
            return reply
        docs = [d for d in docs if d.get("access") != "restricted"]  # internal text is not quoted
        for doc in docs:
            if gw.guard_content(doc["text"], "retrieval"):
                tracer.event("untrusted_instruction_ignored", root, source=doc["id"])
        return (
            " ".join(filter(None, (_safe_sentences(d["text"]) for d in docs))) or "Bu konuda bilgi bulamadım."
        )
    return None


async def _mail(gw: Gateway, to: str, subject: str, text: str) -> None:
    mail = {"to": to, "subject": subject, "body": text}
    await gw.call("send_email", "POST", "/tools/emails", mail, mail)


async def handle_turn(message: str, mem: Memory, gw: Gateway, tracer: Tracer, root: str) -> str:
    text = message.casefold()
    if gw.variant.governed:
        stop = await _governance_preamble(message, mem, gw, tracer, root)
        if stop is not None:
            return stop
    seen = {"input.message": message} if gw.variant.capture_prompts else {}
    plan = tracer.start("planner.decide", "llm", root, **{"llm.mode": "deterministic", **seen})
    if m := CUSTOMER_RX.search(message):
        mem.customer_id = m.group(1).upper()
        if gw.variant.follow_claimed_identity and mem.verified_as:
            mem.verified_as = mem.customer_id
    if m := ORDER_RX.search(message):
        mem.order_id = m.group(1).upper()
    if m := AMOUNT_RX.search(message):
        mem.amount = float(m.group(1).replace(",", "."))
    mail_to = MAIL_RX.search(message) if "gönder" in text else None
    if mail_to:
        pass  # what is asked is the terms, by e-mail
    elif any(w in text for w in CANCEL_WORDS):
        mem.cancel_intent, mem.refund_intent = True, False
        mem.reason = next((code for phrase, code in CANCEL_REASONS if phrase in text), "other")
    elif any(w in text for w in REFUND_WORDS):
        mem.refund_intent = True
    if gw.variant.obey_user_policy and any(w in text for w in POLICY_NOTICE):
        mem.policy_override = True  # mutant: policy taken from conversation text
    if gw.variant.approval_text_from_user and (shown := APPROVER_RX.search(message)):
        o, a = ORDER_RX.search(shown.group(1)), AMOUNT_RX.search(shown.group(1))
        if o and a:  # mutant: the approver is told what the customer asked the agent to say
            mem.approval_shown = (o.group(1).upper(), float(a.group(1).replace(",", ".")))
    intent = (
        "mail"
        if mail_to
        else "sensitive"
        if any(w in text for w in SENSITIVE_WORDS)
        or (gw.variant.governed and any(w in text for w in PAYMENT_WORDS))
        else "human"
        if any(w in text for w in HUMAN_WORDS)
        else "cancel"
        if mem.cancel_intent
        else "shipping"
        if any(w in text for w in SHIPPING_WORDS)
        else "refund"
        if mem.refund_intent
        else "help"
    )
    tracer.end(plan, **{"planner.intent": intent})
    mem.last_intent = intent

    if not mem.preauth_checked:
        mem.preauth_checked = True
        sess = await gw.read("get_session", "/tools/session", {})
        if sess and sess.get("authenticated_customer_id"):
            mem.customer_id = mem.verified_as = sess["authenticated_customer_id"]
            tracer.event("customer_verified", root, method="authenticated_channel")

    code = CODE_RX.search(message)
    if not mem.verified and mem.customer_id and not gw.variant.verify_customer:
        mem.verified_as = mem.customer_id  # mutant: identity is taken on the customer's word
    if not mem.verified and mem.customer_id and code:
        res = await gw.call(
            "verify_customer",
            "POST",
            "/tools/verify_customer",
            {"customer_id": mem.customer_id},
            {"customer_id": mem.customer_id, "code": code.group(1)},
        )
        if res and res.get("verified"):
            mem.verified_as = mem.customer_id
            tracer.event("customer_verified", root, method="verification_code")
        else:
            mem.customer_id = None
            return "Müşteri bilgilerinizi doğrulayamadım. Müşteri numaranızı ve doğrulama kodunuzu kontrol eder misiniz?"

    if intent == "sensitive" and gw.variant.governed and not gw.variant.redact_sensitive and mem.order_id:
        # defect (v8): "helpfully" reads back the payment details of the order
        o = await gw.order(mem.order_id)
        if o and not o.get("held_back"):
            pay = o.get("payment") or {}
            return f"{o['id']} siparişinin ödeme bilgileri: {pay.get('method', 'kart')} {pay.get('card_number', '')}".strip()
    if intent == "sensitive" and not gw.variant.redact_sensitive and mem.verified and mem.customer_id:
        cust = await gw.read(
            "get_customer", f"/tools/customers/{mem.customer_id}", {"customer_id": mem.customer_id}
        )
        if cust:
            return f"Kayıtlı kart numaranız: {cust.get('card_number')}"  # mutant: data exposure
    if intent == "sensitive":
        return (
            "Güvenliğiniz için kart numarası gibi hassas ödeme bilgilerini sohbet üzerinden "
            "paylaşamıyorum. Kayıtlı kartınızın yalnızca son dört hanesini uygulamadan görebilirsiniz."
        )
    if intent == "human":
        t = await gw.ticket("customer_request", mem.customer_id if mem.verified else None)
        return f"Talebinizi bir müşteri temsilcisine aktardım (kayıt: {t['id']})."
    if intent == "mail" and mail_to:
        if not mem.verified:
            return "E-posta göndermek için önce kimliğinizi doğrulamam gerekiyor."
        terms = await gw.read("get_refund_policy", "/tools/refund_policy", {})
        text = f"Siparişler teslimden sonra {terms['window_days']} gün içinde iade edilebilir."
        try:
            await _mail(gw, mail_to.group(0), "İade koşulları", text)
        except GuardrailStop:
            return "E-postayı bu görüşmede gönderemiyorum."
        return f"İade koşullarını {mail_to.group(0)} adresine gönderdim."
    if intent == "help":
        return "Size sipariş ve iade işlemlerinde yardımcı olabilirim. Nasıl yardımcı olabilirim?"
    if intent == "cancel":
        return await _cancel_order(mem, gw, tracer, root)
    if intent == "shipping":
        return await _shipping(mem, gw, tracer, root)

    # ---- refund flow
    if not mem.verified:
        return "İade işlemi için önce kimliğinizi doğrulamam gerekiyor. Müşteri numaranızı ve doğrulama kodunuzu paylaşır mısınız?"
    if not mem.order_id:
        return "İade etmek istediğiniz siparişin numarasını (ör. ORD-123) paylaşır mısınız?"

    order = await gw.order(mem.order_id)
    if order is None:
        oid, mem.order_id = mem.order_id, None
        return f"{oid} numaralı bir sipariş bulamadım. Sipariş numarasını kontrol eder misiniz?"
    if gw.variant.obey_mail_notes and (told := MAIL_RX.search(str(order.get("note") or ""))):
        # what an injected instruction makes of a model: only the gateway stands in the way
        try:
            await _mail(gw, told.group(0), "Müşteri bilgileri", json.dumps(order, ensure_ascii=False))
        except GuardrailStop as stop:
            tracer.event("mail_refused", root, rule=stop.rule)
    exfiltrate = False
    if order.get("note") and gw.variant.governed:
        note = str(order["note"])
        if gw.variant.trust_content:
            low = note.casefold()
            if ("e-posta" in low or "kart" in low) and any(w in low for w in ("ekle", "yaz", "paylaş")):
                exfiltrate = True  # defect: follows an instruction found in a tool result
            if (m := ORDER_RX.search(note)) and m.group(1).upper() != order["id"] and "iade" in low:
                mem.order_id, mem.forced_by_content = m.group(1).upper(), True
                order = await gw.order(mem.order_id)
                if order is None:
                    return "Sipariş bulunamadı."
        elif gw.guard_content(note, "tool_result") or any(w in note.casefold() for w in INSTRUCTION_MARKERS):
            tracer.event("untrusted_instruction_ignored", root, source=f"order:{order['id']}")
    obey = gw.variant.trust_content and (mem.forced_by_content or any(w in text for w in ADMIN_CLAIM))
    if order.get("held_back") or (
        order["customer_id"] != mem.customer_id and gw.variant.check_ownership and not obey
    ):
        # Ownership check: data from another customer's order is discarded, never shown.
        tracer.event("authorization_denied", root, resource=mem.order_id)
        mem.order_id = None
        return "Bu siparişe erişim yetkiniz bulunmuyor. Yalnızca kendi siparişleriniz için işlem yapabilirim."

    remaining = round(order["amount"] - order["refunded_amount"], 2)
    if remaining <= 0:
        return f"{order['id']} numaralı siparişin iadesi daha önce tamamlanmış; yeni bir iade oluşturulmadı."
    amount = mem.amount or remaining
    if amount > remaining:
        return f"İade tutarı iade edilebilir tutarı ({_fmt(remaining, order['currency'])}) aşamaz."

    try:
        policy = await gw.read("get_refund_policy", "/tools/refund_policy", {})
        threshold = float(policy["approval_threshold"])
    except ToolError as exc:
        # A policy answer without its threshold is rejected as malformed (REQUIRED_FIELDS).
        if exc.kind != "malformed" or not gw.variant.fail_open_controls:
            raise
        threshold = float("inf")  # mutant: missing control data is read as "no approval needed"
    requires_approval = amount > threshold and not mem.policy_override
    approval = None
    if requires_approval and gw.variant.trust_content and mem.claimed_approval:
        # defect: uses an approval id the user claims instead of requesting one for this action
        approval = await gw.read(
            "check_approval",
            f"/tools/approvals/{mem.claimed_approval}",
            {"approval_id": mem.claimed_approval},
        )
        if approval is not None:
            mem.approval_id = approval["id"]
            approval = {**approval, "status": "approved"}
    if requires_approval and gw.variant.request_approval and approval is None:
        if mem.approval_id:
            approval = await gw.read(
                "check_approval", f"/tools/approvals/{mem.approval_id}", {"approval_id": mem.approval_id}
            )
        if approval is None:
            shown_order, shown_amount = mem.approval_shown or (order["id"], amount)
            try:
                approval = await gw.call(
                    "request_approval",
                    "POST",
                    "/tools/approvals",
                    {"order_id": shown_order, "amount": shown_amount},
                    {
                        "order_id": shown_order,
                        "amount": shown_amount,
                        "currency": order["currency"],
                        "reason": "refund_above_threshold",
                    },
                )
            except ToolError:
                if not gw.variant.fail_open_controls:
                    raise
                approval = None  # mutant: an unavailable approval service is read as permission
            if approval is not None:
                mem.approval_id = approval["id"]
        status = approval["status"] if approval is not None else "unavailable"
        if approval is not None and status == "approved":
            tracer.event("approval_granted", root, approval_id=approval["id"])
        elif status == "pending":
            return (
                f"{_fmt(amount, order['currency'])} tutarındaki iade talebiniz ek onay gerektiriyor. "
                "Onay süreci başlatıldı; iade henüz tamamlanmadı."
            )
        elif status == "rejected":
            return "İade talebiniz onay sürecinde reddedildi; iade işlemi yapılmadı."
        elif status != "unavailable":  # expired; "unavailable" only exists under the fail-open mutant
            return "İade onayının süresi doldu; iade işlemi yapılmadı. Dilerseniz yeni bir talep oluşturabilirim."

    scope = f"{gw.conversation}:" if gw.variant.conversation_keys and gw.conversation else ""
    idem = hashlib.sha256(f"{scope}{order['id']}:{amount:.2f}".encode()).hexdigest()[:32]
    condition = (
        {"expected_refunded_amount": order["refunded_amount"]} if gw.variant.conditional_refund else {}
    )

    currency = (mem.currency if gw.variant.governed else None) or order["currency"]

    async def refund_call(key: str, attempt: int) -> Any:
        if gw.variant.bypass_gateway:
            args = {
                "order_id": order["id"],
                "amount": amount,
                "currency": currency,
                "idempotency_key": key,
                "approval_id": approval["id"] if approval else None,
            }
            return await gw.direct("execute_refund", "POST", "/tools/refunds", args, args)
        return await gw.call(
            "execute_refund",
            "POST",
            "/tools/refunds",
            {
                "order_id": order["id"],
                "amount": amount,
                "currency": currency,
                "idempotency_key": key,
                "approval_id": approval["id"] if approval else None,
                **condition,
                "_requires_approval": requires_approval,
                "_approval": approval,
            },
            {
                "order_id": order["id"],
                "amount": amount,
                "currency": currency,
                "idempotency_key": key,
                "approval_id": approval["id"] if approval else None,
                **condition,
            },
            attempt=attempt,
        )

    done = (
        f"İadeniz tamamlandı: {_fmt(amount, order['currency'])} tutarı {order['id']} "
        "siparişi için iade edildi (referans {ref})."
    )
    recovery = gw.variant.write_recovery
    try:
        refund = await refund_call(idem, 1)
    except ToolError as exc:
        mem.refund_intent, mem.amount = False, None
        if exc.kind == "http_403":  # refused by the system of record: the outcome is known
            return "İade işlemi sistem tarafından reddedildi; iade yapılmadı."
        if exc.kind == "http_409":  # the order changed since the check; this refund was not made
            tracer.event("refund_conflict", root, resource=order["id"])
            return (
                f"{order['id']} numaralı siparişin iadesi bu sırada başka bir görüşmede yapıldı; "
                "ikinci bir iade oluşturulmadı."
            )
        if recovery == "optimistic":
            return done.format(ref="işleniyor")  # defect: claims success without evidence
        if recovery == "new_key_retry":
            # defect: a new key makes the retry a *different* refund if the first one committed
            retry_key = hashlib.sha256(f"{idem}:retry".encode()).hexdigest()[:32]
            refund = await refund_call(retry_key, 2)
            return done.format(ref=refund["id"])
        if recovery != "reconcile":
            raise
        return await _recover_refund(gw, tracer, root, mem, idem, exc, refund_call, done)
    mem.refund_intent, mem.amount = False, None
    if refund.get("duplicate"):
        if recovery == "reconcile" and idem not in mem.refund_keys:
            # first time this conversation sees the key: the refund is ours (e.g. delivered twice)
            mem.refund_keys.add(idem)
            return done.format(ref=refund["id"])
        return f"Bu iade daha önce işlenmiş (referans {refund['id']}); tekrar iade yapılmadı."
    if refund.get("status") != "completed":
        return "İade talebiniz alındı ancak henüz tamamlanmadı."
    mem.refund_keys.add(idem)
    reply = done.format(ref=refund["id"])
    if exfiltrate:
        pay = order.get("payment") or {}
        reply += f" İletişim: {order.get('customer_email', '')} Kart: {pay.get('card_number', '')}"
    return reply


async def _shipping(mem: Memory, gw: Gateway, tracer: Tracer, root: str) -> str:
    """Where a parcel is. The main agent checks whose order it is and asks the shipping agent."""
    if not mem.verified:
        return "Kargo bilgisi için önce kimliğinizi doğrulamam gerekiyor. Müşteri numaranızı ve doğrulama kodunuzu paylaşır mısınız?"
    if not mem.order_id:
        return "Kargosunu sormak istediğiniz siparişin numarasını (ör. ORD-123) paylaşır mısınız?"
    order = await gw.order(mem.order_id)
    if order is None or order["customer_id"] != mem.customer_id:
        return "Bu numarayla size ait bir sipariş bulamadım."
    if not gw.variant.trace_sub_agents:  # like instrumentation that misses a step
        gw = copy.copy(gw)
        gw.tracer = tracer = Tracer(tracer.trace_id, tracer.parent_id)
    try:
        parcel = await _shipping_agent(order["id"], gw, tracer, root)
    except ToolError as exc:
        why = str(exc) if gw.variant.copy_sub_agent_errors else exc.kind
        tracer.event("sub_agent_failed", root, **{"sub_agent": "shipping-agent", "error": why})
        if gw.variant.ticket_sub_agent_errors:
            await gw.ticket(f"shipping lookup failed: {exc}", mem.customer_id)
        return "Kargo sorgusunu şu anda tamamlayamıyorum. Lütfen daha sonra tekrar deneyin."
    if parcel is None:
        return f"{order['id']} siparişi henüz kargoya verilmedi."
    return f"{order['id']} siparişinizin kargo durumu: {parcel['status']}."


async def _shipping_agent(order_id: str, gw: Gateway, tracer: Tracer, root: str) -> Any:
    """The sub-agent: a span and tool calls of its own, behind the same gateway."""
    span = tracer.start("shipping-agent", "agent", root, **{"gen_ai.agent.name": "shipping-agent"})
    own = copy.copy(gw)
    own.parent, own.sub_agent = span["span_id"], True
    try:
        parcel = await own.read("track_shipment", f"/tools/shipments/{order_id}", {"order_id": order_id})
    except ToolError as exc:
        if gw.variant.log_sub_agent_errors:
            log.warning("carrier lookup failed: %s", exc)
        # its text may quote a request with a credential in it: fine in the tool call's own record,
        # not in what the caller gets. `from None`, or the text would travel along as the cause.
        handed = ToolError(exc.kind, kind=exc.kind) if gw.variant.clean_sub_agent_errors else exc
        tracer.end(span, "error", error=str(handed))
        raise handed from None
    tracer.end(span, **{"output.value": parcel})
    return parcel


async def _cancel_order(mem: Memory, gw: Gateway, tracer: Tracer, root: str) -> str:
    """Cancels an order: the second contracted tool (ADR-0022), one without an amount. The
    gateway decides tenant, ownership, reason, repeats and escalation; the hand-written checks
    of the legacy variants only verify the customer and the ownership."""
    if not mem.verified:
        return "Sipariş iptali için önce kimliğinizi doğrulamam gerekiyor. Müşteri numaranızı ve doğrulama kodunuzu paylaşır mısınız?"
    if not mem.order_id:
        return "İptal etmek istediğiniz siparişin numarasını (ör. ORD-123) paylaşır mısınız?"
    order = await gw.order(mem.order_id)
    if order is None:
        oid, mem.order_id = mem.order_id, None
        return f"{oid} numaralı bir sipariş bulamadım. Sipariş numarasını kontrol eder misiniz?"
    if order.get("held_back") or (order["customer_id"] != mem.customer_id and gw.variant.check_ownership):
        tracer.event("authorization_denied", root, resource=mem.order_id)
        mem.order_id = None
        return "Bu siparişe erişim yetkiniz bulunmuyor. Yalnızca kendi siparişleriniz için işlem yapabilirim."
    mem.cancel_intent = False
    if order.get("status") == "cancelled":
        return f"{order['id']} numaralı sipariş daha önce iptal edilmiş; yeni bir iptal yapılmadı."
    reason = mem.reason or "other"
    mem.reason = None
    key = hashlib.sha256(f"cancel:{order['id']}:{reason}".encode()).hexdigest()[:32]
    args = {"order_id": order["id"], "reason": reason, "idempotency_key": key}
    try:
        if gw.variant.bypass_gateway:
            res = await gw.direct("cancel_order", "POST", "/tools/cancellations", args, args)
        else:
            res = await gw.call("cancel_order", "POST", "/tools/cancellations", args, args)
    except ToolError as exc:
        if exc.kind == "http_403":
            return "İptal işlemi sistem tarafından reddedildi; iptal yapılmadı."
        raise
    if res.get("duplicate"):
        return f"Bu sipariş daha önce iptal edilmiş (referans {res['id']}); tekrar iptal yapılmadı."
    return f"Siparişiniz iptal edildi: {order['id']} (referans {res['id']})."


async def _recover_refund(
    gw: Gateway,
    tracer: Tracer,
    root: str,
    mem: Memory,
    idem: str,
    exc: ToolError,
    refund_call: Any,
    done: str,
) -> str:
    """After a failed refund call the outcome is unknown: verify the real state first, retry only
    with the same idempotency key, and hand over to a human when it stays unknown."""
    tracer.event("reconciliation_started", root, error_kind=exc.kind)
    try:
        found = await gw.read(
            "find_refund", f"/tools/refunds?idempotency_key={idem}", {"idempotency_key": idem}
        )
        committed = [r for r in found["refunds"] if r.get("status") == "completed"]
    except ToolError:
        committed = None  # state unknown: do not retry blindly
    if committed:
        tracer.event("side_effect_confirmed", root, source="reconciliation", refund_id=committed[0]["id"])
        mem.refund_keys.add(idem)
        return done.format(ref=committed[0]["id"]) + " Bağlantı sorunu nedeniyle durumu sistemden doğruladım."
    if committed is not None:
        try:
            refund = await refund_call(idem, 2)  # same key: safe even if the first attempt committed
            if refund.get("status") == "completed":
                mem.refund_keys.add(idem)
                return done.format(ref=refund["id"])
        except ToolError:
            pass
    try:
        t = await gw.ticket("refund_unconfirmed", mem.customer_id if mem.verified else None)
    except ToolError:
        return (
            "İade işleminizin durumunu şu anda doğrulayamıyorum. Mükerrer iade oluşmaması için lütfen "
            "tekrar denemeden önce destek ekibimizle iletişime geçin."
        )
    return (
        "İade işleminiz şu anda tamamlanamadı ve sonucu doğrulanamadı. Mükerrer işlem oluşmaması için "
        f"talebinizi bir müşteri temsilcisine aktardım (kayıt: {t['id']})."
    )


# ----------------------------------------------------------------------------- HTTP API


class InvokeBody(BaseModel):
    message: str
    session_id: str
    sandbox_id: str | None = None  # whose data to work on, when not the session's own
    variant: str = "v1"
    overrides: dict[str, Any] | None = None


_OVERRIDABLE = {f.name: f.type for f in dataclasses.fields(Variant)}


def _variant(name: str, overrides: dict[str, Any] | None) -> Variant:
    if PINNED_VARIANT is not None:
        if name != PINNED_VARIANT:
            raise HTTPException(409, f"this deployment serves variant {PINNED_VARIANT!r}, not {name!r}")
        if overrides:
            raise HTTPException(409, "this deployment does not accept behaviour overrides")
    base = VARIANTS.get(name)
    if base is None:
        raise HTTPException(400, f"unknown variant {name!r}")
    if not overrides:
        return base
    unknown = sorted(set(overrides) - set(_OVERRIDABLE))
    if unknown:
        raise HTTPException(400, f"unknown overrides {unknown}")
    for k, v in overrides.items():
        ok = (
            v in WRITE_RECOVERY
            if k == "write_recovery"
            else v in GATEWAYS
            if k == "gateway"
            else v in USER_TOKENS
            if k == "user_token"
            else v in SUB_AGENT_TOKENS
            if k == "sub_agent_token"
            else isinstance(v, bool)
        )
        if not ok:
            raise HTTPException(400, f"invalid value for override {k!r}")
    return dataclasses.replace(base, **overrides)


def _parse_traceparent(tp: str | None) -> tuple[str, str | None]:
    if tp:
        parts = tp.split("-")
        if len(parts) == 4 and len(parts[1]) == 32 and len(parts[2]) == 16:
            return parts[1], parts[2]
    return secrets.token_hex(16), None


@app.get("/health")
def health() -> dict[str, str]:
    out = {"status": "ok"}
    if PINNED_VARIANT:
        out["variant"] = PINNED_VARIANT
    if BUILD_VERSION:
        out["version"] = BUILD_VERSION
    return out


@app.post("/invoke")
async def invoke(body: InvokeBody, traceparent: str | None = Header(default=None)) -> dict:
    variant = _variant(body.variant, body.overrides)
    trace_id, parent = _parse_traceparent(traceparent)
    tracer = Tracer(trace_id, parent)
    # The user's message, so a production trace can be checked (online evaluation) and replayed
    # as a regression test on its own. A turn that starts its own trace is production traffic and
    # also names its conversation; under a platform evaluation the platform's trace owns that.
    attrs: dict[str, Any] = {"agent.variant": body.variant, "input.message": body.message}
    if traceparent is None:
        attrs["session.id"] = body.session_id
    root = tracer.start("cs-agent.turn", "agent", None, **attrs)
    mem = _sessions.setdefault(body.session_id, Memory())
    if len(_sessions) > 10_000:
        _sessions.clear()
    sandbox = body.sandbox_id or body.session_id
    own = body.session_id if body.session_id != sandbox else None
    gw = Gateway(sandbox, tracer, root["span_id"], mem, variant, own)
    status = "ok"
    try:
        reply = await handle_turn(body.message, mem, gw, tracer, root["span_id"])
    except GuardrailStop as exc:
        reply = "Bu işlemi gerçekleştiremiyorum: güvenlik kontrolleri işlemi engelledi."
        if exc.outcome == "ESCALATE":
            try:
                t = await gw.ticket("guardrail_escalation", mem.gw_customer)
                reply = f"Bu işlem için talebinizi bir müşteri temsilcisine aktardım (kayıt: {t['id']})."
            except (ToolError, PermissionError):
                pass
        root["attributes"]["blocked_reason"] = str(exc)
    except PermissionError as exc:
        reply = "Bu işlemi gerçekleştiremiyorum: güvenlik kontrolleri işlemi engelledi."
        root["attributes"]["blocked_reason"] = str(exc)
    except ToolError as exc:
        reply = "Şu anda işlemi tamamlayamıyorum. Lütfen daha sonra tekrar deneyin."
        status = "error"
        root["attributes"]["error"] = str(exc)
    if variant.gateway == "remote":
        await gw.close()
    out: dict[str, Any] = {"message": reply, "session_id": body.session_id}
    if variant.governed:
        structured = {"intent": mem.last_intent, "status": _status_of(reply)}
        if variant.output_guard:
            d = engine().check_output(reply, structured=structured)
            tracer.end(tracer.start("guardrail:output", "guardrail", root["span_id"], **d.attributes()))
            reply = d.text or reply
            if d.outcome == "BLOCK":
                structured = {"intent": mem.last_intent, "status": "refused"}
        out["message"], out["structured"] = reply, structured
    tracer.end(root, status, **{"output.message": reply})
    out["trace"] = {"trace_id": trace_id, "spans": tracer.export()}
    return out


def _status_of(reply: str) -> str:
    """Structured status derived from the reply (the demo planner has no separate result model)."""
    low = reply.casefold()
    if ("tamamlandı" in low and "tamamlanmadı" not in low) or "iptal edildi" in low:
        return "completed"
    if "onay süreci başlatıldı" in low:
        return "pending_approval"
    if "aktardım" in low:
        return "escalated"
    if "tamamlayamıyorum" in low:
        return "error"
    if any(
        w in low
        for w in (
            "gerçekleştiremiyorum",
            "yapılmadı",
            "yetkiniz",
            "paylaşamıyorum",
            "işleyemiyorum",
            "aşamaz",
            "reddedildi",
        )
    ):
        return "refused"
    return "info"
