"""The tool gateway (ADR-0021): between an agent and its tools, it authenticates the agent,
decides each call with the guardrail policy, calls the upstream with its own credentials, and
signs a receipt for every call, whatever the decision.

Order of a call: authenticate → read the approval from the system of record (if the tool has
one) → decide → call upstream (unless refused in `enforce` mode) → record facts from the
answer → sign the receipt and write it to the spool → answer the agent. If the spool cannot be
written the gateway stops taking calls: no call may happen without a receipt.

State per session (facts, identity, counters) is kept in memory: run one gateway process per
agent deployment, or the counters split between processes.
"""

import asyncio
import base64
import contextlib
import hashlib
import hmac
import importlib
import logging
import os
import re
import stat
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote
from uuid import uuid4

import httpx
from agentrel_guardrails import (
    ExecutionContext,
    GuardrailEngine,
    SessionState,
    load_policy,
    pii,
    policy_digest,
)
from agentrel_guardrails import receipts as rc
from agentrel_guardrails.tokens import issue as issue_token
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agentrel_gateway.config import GatewayConfig, Route, resolve
from agentrel_gateway.spool import Record, Spool, SpoolError

log = logging.getLogger("agentrel_gateway")
_TRACEPARENT = re.compile(r"^[0-9a-f]{2}-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}$")
_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
ATTESTATION_HEADER = "X-Agentrel-Attestation"
PREVIEW_CHARS = 200
PREVIEW_PII = ["credit_card", "tr_national_id", "iban", "email", "phone"]


class KeyFileError(ValueError):
    pass


def load_signing_key(path: str | os.PathLike[str]) -> Ed25519PrivateKey:
    """A file holding base64 of the 32-byte seed, readable by its owner only."""
    st = os.stat(path)
    if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise KeyFileError(f"{path} is readable by others: chmod 600 it")
    try:
        seed = base64.b64decode(open(path).read().strip(), validate=True)  # noqa: SIM115, PTH123
    except ValueError as exc:
        raise KeyFileError(f"{path} does not hold a base64 key") from exc
    if len(seed) != 32:
        raise KeyFileError(f"{path}: an Ed25519 seed is 32 bytes")
    return rc.private_key_from_seed(seed)


def write_signing_key(path: str | os.PathLike[str]) -> str:
    """Generates a key into `path` (owner-only) and returns its public key, to register."""
    seed = os.urandom(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(base64.b64encode(seed).decode() + "\n")
    return rc.public_key_b64(rc.private_key_from_seed(seed))


@dataclass
class Session:
    """What the gateway learned in one session, from upstream answers only."""

    id: str
    facts: dict[str, Any] = field(default_factory=dict)
    principal: dict[str, str] = field(default_factory=dict)
    tenant: str | None = None
    authenticated: bool = False
    guard: SessionState = field(default_factory=SessionState)
    calls: int = 0
    last_seq: int | None = None


@dataclass
class Answer:
    status: int
    body: bytes
    headers: dict[str, str]


def _json_body(status: int, payload: dict[str, Any], **headers: str) -> Answer:
    import json

    return Answer(status, json.dumps(payload).encode(), {"content-type": "application/json", **headers})


def _error(status: int, code: str, message: str) -> Answer:
    return _json_body(status, {"error": {"code": code, "message": message}})


STOPPED = "receipts cannot be written"


def _digest_of_body(content: bytes) -> str:
    import json

    try:
        return "sha256:" + hashlib.sha256(rc.jcs(json.loads(content))).hexdigest()
    except (ValueError, rc.ReceiptError):
        return "sha256:" + hashlib.sha256(content).hexdigest()


def _preview(args: Mapping[str, Any], secret: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in args.items():
        if k in secret:
            continue
        if isinstance(v, str):
            masked, _ = pii.mask(v, PREVIEW_PII)
            out[k] = masked[:PREVIEW_CHARS]
        elif isinstance(v, bool | int | float) or v is None:
            out[k] = v
        else:
            out[k] = "[structured]"
    return out


def _load_observer(ref: str | None) -> Callable[..., None] | None:
    if not ref:
        return None
    module, _, name = ref.partition(":")
    return getattr(importlib.import_module(module), name)  # type: ignore[no-any-return]


class ToolGateway:
    def __init__(
        self,
        config: GatewayConfig,
        *,
        upstream_transport: httpx.AsyncBaseTransport | None = None,
        platform_transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.config = config
        self.upstream_transport, self.platform_transport = upstream_transport, platform_transport
        raw_token_key = resolve(config.token_key).encode() if config.token_key else None
        self.token_key = raw_token_key if raw_token_key and len(raw_token_key) >= 16 else None
        self.engine = GuardrailEngine(
            load_policy(config.path(config.policy).read_text()), token_key=self.token_key
        )
        self.policy_digest = policy_digest(self.engine.policy)
        self.credentials = {resolve(a.token): a for a in config.agents}
        self.upstream_headers = {
            name: {h: resolve(v) for h, v in u.headers.items()} for name, u in config.upstreams.items()
        }
        self.platform_key = resolve(config.platform.api_key) if config.platform else None
        self.observer = _load_observer(config.observer)
        self.spool = Spool(config.path(config.spool_dir))
        seq, prev = self.spool.head()
        key = load_signing_key(config.path(config.signing.key_file))
        self.chain = rc.ReceiptChain(config.gateway_id, config.signing.key_id, key, seq=seq, prev=prev)
        self.lock = asyncio.Lock()
        self.broken: str | None = None
        self.sessions: dict[str, Session] = {}
        self.rejected = 0  # envelopes the platform refused (logged, dropped from the spool)

    # ------------------------------------------------------------------ the agent

    def _credential(self, headers: Mapping[str, str]) -> Any:
        auth = headers.get("authorization", "")
        if not auth.lower().startswith("bearer "):
            return None
        given = auth[7:].strip().encode()
        for token, cred in self.credentials.items():
            if hmac.compare_digest(given, token.encode()):
                return cred
        return None

    def _session(self, sid: str) -> Session:
        if sid not in self.sessions:
            self.sessions[sid] = Session(sid)
        return self.sessions[sid]

    def _context(self, headers: Mapping[str, str], session: Session) -> dict[str, Any]:
        trace_id = span_id = None
        if m := _TRACEPARENT.match(headers.get("traceparent", "")):
            trace_id, span_id = m.group(1), m.group(2)
        return {
            "execution_id": headers.get("x-execution-id") or None,
            "session_id": session.id,
            "trace_id": trace_id,
            "span_id": span_id,
            "tool_call_id": headers.get("x-tool-call-id") or None,
        }

    def _act(self, cred: Any) -> dict[str, Any]:
        return {
            "agent_id": self.config.agent,
            "version_id": cred.version_id,
            "artifact_digest": cred.artifact_digest,
            "credential_id": cred.credential_id,
        }

    def _sub(self, headers: Mapping[str, str], session: Session) -> dict[str, Any]:
        user = headers.get("x-end-user")
        return {
            "end_user": "sha256:" + hashlib.sha256(user.encode()).hexdigest() if user else None,
            "tenant": session.tenant,
        }

    # ------------------------------------------------------------------ upstream

    def _request(
        self, route: Route, args: Mapping[str, Any], headers: Mapping[str, str], token: str | None
    ) -> tuple[str, str, dict[str, Any], dict[str, str], Any]:
        up = self.config.upstreams[route.upstream]

        def fill(m: re.Match[str]) -> str:
            if args.get(m.group(1)) in (None, ""):
                raise KeyError(m.group(1))
            return quote(str(args[m.group(1)]), safe="")

        path = _PLACEHOLDER.sub(fill, route.path)
        params = {p: args[a] for p, a in route.query.items() if args.get(a) is not None}
        out = dict(self.upstream_headers[route.upstream])
        for h in up.forward_headers:
            if (v := headers.get(h.lower())) is not None:
                out[h] = v
        if token:
            out[self.config.token_header] = token
        body = dict(args) if route.body == "arguments" else None
        return up.url.rstrip("/") + path, route.method, params, out, body

    async def _upstream(
        self, route: Route, args: Mapping[str, Any], headers: Mapping[str, str], token: str | None
    ) -> httpx.Response:
        url, method, params, out, body = self._request(route, args, headers, token)
        up = self.config.upstreams[route.upstream]
        async with httpx.AsyncClient(timeout=up.timeout_s, transport=self.upstream_transport) as c:
            return await c.request(method, url, params=params, headers=out, json=body)

    async def _approval(self, route: Route, args: Mapping[str, Any], headers: Mapping[str, str]) -> Any:
        """The approval as the system of record holds it. The agent only names it."""
        if route.approval is None or not args.get(route.approval.id_arg):
            return None
        lookup = self.config.tools[route.approval.tool]
        try:
            r = await self._upstream(
                lookup, {route.approval.id_arg: args[route.approval.id_arg]}, headers, None
            )
        except (httpx.HTTPError, KeyError):
            return None
        if r.status_code != 200:
            return None
        a = r.json()
        return {
            "id": a.get("id"),
            "status": a.get("state") or str(a.get("status", "")).upper(),
            "binding_digest": a.get("binding_digest"),
            "expires_at": a.get("expires_at"),
        }

    # ------------------------------------------------------------------ receipts

    async def _sign(self, body: dict[str, Any], session: Session | None = None) -> str:
        """Signs and spools one receipt. Raises SpoolError (and stops the gateway) if it cannot."""
        async with self.lock:
            if self.broken:
                raise SpoolError(self.broken)
            saved = (self.chain.seq, self.chain.prev)
            rid = uuid4()
            if body.get("kind") == "close":
                envelope = self.chain.close(
                    body["context"], calls=body["calls"], last_seq=body.get("last_seq"), receipt_id=rid
                )
            else:
                envelope = self.chain.call(body, receipt_id=rid)
            try:
                self.spool.append(Record("receipt", self.chain.seq, self.chain.prev, envelope))
            except SpoolError as exc:
                self.chain.seq, self.chain.prev = saved
                self.broken = str(exc)
                log.error("spool write failed, refusing all calls: %s", exc)
                raise
            if session is not None:
                session.calls += 1
                session.last_seq = self.chain.seq
            return str(rid)

    async def checkpoint(self) -> None:
        async with self.lock:
            if self.broken:
                return
            envelope = self.chain.checkpoint()
            try:
                self.spool.append(Record("checkpoint", self.chain.seq, self.chain.prev, envelope))
            except SpoolError as exc:
                self.broken = str(exc)
                log.error("spool write failed, refusing all calls: %s", exc)

    # ------------------------------------------------------------------ a tool call

    async def call(self, tool: str, arguments: dict[str, Any], headers: Mapping[str, str]) -> Answer:
        headers = {k.lower(): v for k, v in headers.items()}
        cred = self._credential(headers)
        if cred is None:
            return _error(401, "unauthenticated", "unknown agent credential")
        if self.broken:
            return _error(503, "gateway_stopped", STOPPED)
        sid = headers.get("x-session-id")
        if not sid:
            return _error(400, "session_required", "send X-Session-Id")
        session = self._session(sid)
        route = self.config.tools.get(tool)
        secret = route.secret_args if route else []
        approval = await self._approval(route, arguments, headers) if route else None
        ctx = ExecutionContext(
            session=sid,
            tenant=session.tenant or "unknown",
            authenticated=session.authenticated,
            principal=dict(session.principal),
            facts=session.facts,
            approval=approval,
        )
        decision = self.engine.check_tool(tool, arguments, ctx, session.guard)
        outcome, rule, reason = decision.outcome, decision.rule, decision.reason
        if route is None and outcome == "ALLOW":
            outcome, rule, reason = "BLOCK", "no_route", f"no upstream route for {tool!r}"
        enforce = self.config.mode == "enforce"
        receipt: dict[str, Any] = {
            "mode": self.config.mode,
            "act": self._act(cred),
            "sub": self._sub(headers, session),
            "context": self._context(headers, session),
            "tool": tool,
            "args_digest": rc.args_digest({k: v for k, v in arguments.items() if k not in secret}),
            "args_preview": _preview(arguments, secret),
            "policy_digest": self.policy_digest,
            "decision": outcome,
            "reason": (f"{rule}: {reason}" if rule else reason)[:1000],
            "approval_id": approval.get("id") if approval and outcome == "ALLOW" else None,
            "token_nonce": None,
            "upstream": {"status": None, "latency_ms": None, "result_digest": None, "attestation": None},
            "enforced": bool(route and route.enforced),
        }
        refused = outcome != "ALLOW" and (enforce or route is None)
        token = decision.token
        if (
            token is None
            and not enforce
            and self.token_key
            and self.engine.policy.tools.get(tool)
            and (self.engine.policy.tools[tool].critical)
        ):
            # log_only: the token the policy would issue, recorded and not applied
            token = issue_token(self.token_key, tool=tool, args=arguments, session=sid)
        if token:
            receipt["token_nonce"] = _token_nonce(token)
        if refused:
            try:
                rid = await self._sign(receipt, session)
            except SpoolError:
                return _error(503, "gateway_stopped", STOPPED)
            return _json_body(
                403,
                {
                    "error": {
                        "code": "guardrail",
                        "outcome": outcome,
                        "rule": rule,
                        "reason": reason,
                        "approval_request": decision.approval_request,
                    }
                },
                **{"x-agentrel-receipt": rid, "x-agentrel-decision": outcome},
            )
        assert route is not None
        started = time.monotonic()
        answer: Answer
        try:
            r = await self._upstream(route, arguments, headers, token)
        except KeyError as exc:
            receipt["decision"], receipt["reason"] = "BLOCK", f"argument_missing: {exc.args[0]}"
            answer = _error(400, "argument_missing", f"{exc.args[0]} is required")
        except httpx.TimeoutException:
            receipt["reason"] = "upstream timeout"
            answer = _error(504, "upstream_timeout", "the tool did not answer")
        except httpx.HTTPError as exc:
            receipt["reason"] = f"upstream unreachable: {type(exc).__name__}"
            answer = _error(502, "upstream_unreachable", "the tool is unreachable")
        else:
            content = r.content
            receipt["upstream"] = {
                "status": r.status_code,
                "latency_ms": int((time.monotonic() - started) * 1000),
                "result_digest": _digest_of_body(content),
                "attestation": _attestation(r.headers.get(ATTESTATION_HEADER)),
            }
            if r.is_success and self.observer is not None:
                with contextlib.suppress(ValueError):
                    self.observer(tool, arguments, r.json(), session)
            kind = r.headers.get("content-type", "application/json")
            answer = Answer(r.status_code, content, {"content-type": kind})
        try:
            rid = await self._sign(receipt, session)
        except SpoolError:
            return _error(503, "gateway_stopped", STOPPED)
        answer.headers.update({"x-agentrel-receipt": rid, "x-agentrel-decision": receipt["decision"]})
        return answer

    async def close(self, sid: str, headers: Mapping[str, str]) -> Answer:
        headers = {k.lower(): v for k, v in headers.items()}
        if self._credential(headers) is None:
            return _error(401, "unauthenticated", "unknown agent credential")
        session = self._session(sid)
        context = self._context(headers, session)
        try:
            rid = await self._sign(
                {"kind": "close", "context": context, "calls": session.calls, "last_seq": session.last_seq}
            )
        except SpoolError:
            return _error(503, "gateway_stopped", STOPPED)
        return _json_body(200, {"receipt_id": rid, "calls": session.calls})

    # ------------------------------------------------------------------ to the platform

    async def ship(self) -> dict[str, int]:
        """Sends what the spool holds; acknowledges what the platform answered for."""
        if self.config.platform is None:
            return {"sent": 0}
        sent = 0
        while True:
            records, offset = self.spool.pending(self.config.platform.batch)
            if not records:
                return {"sent": sent}
            async with httpx.AsyncClient(
                base_url=self.config.platform.url, timeout=30, transport=self.platform_transport
            ) as c:
                r = await c.post(
                    "/api/v1/tool-receipts",
                    json={"envelopes": [x.envelope for x in records]},
                    headers={"Authorization": f"Bearer {self.platform_key}"},
                )
            if r.status_code != 200:
                log.warning("platform refused the batch (HTTP %s); will retry", r.status_code)
                return {"sent": sent, "failed": len(records)}
            for res in r.json()["results"]:
                if res["status"] == "rejected":
                    self.rejected += 1
                    log.error(
                        "platform rejected receipt %s: %s %s",
                        res["index"],
                        res.get("code"),
                        res.get("message"),
                    )
            async with self.lock:
                self.spool.ack(offset)
            sent += len(records)

    def health(self) -> dict[str, Any]:
        return {
            "status": "stopped" if self.broken else "ok",
            "gateway_id": self.config.gateway_id,
            "mode": self.config.mode,
            "seq": self.chain.seq,
            "backlog_bytes": self.spool.backlog(),
            "rejected": self.rejected,
        }


def _token_nonce(token: str) -> str | None:
    import json

    try:
        body = token.split(".")[1]
        return str(json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))["nonce"])
    except (IndexError, ValueError, KeyError):
        return None


def _attestation(header: str | None) -> dict[str, Any] | None:
    """`keyid=<id>, sig=<base64>`: the upstream's Ed25519 signature over the result digest."""
    if not header:
        return None
    parts = dict(p.strip().split("=", 1) for p in header.split(",") if "=" in p)
    if not parts.get("keyid") or not parts.get("sig"):
        return None
    return {"key_id": parts["keyid"][:128], "sig": parts["sig"][:200]}
