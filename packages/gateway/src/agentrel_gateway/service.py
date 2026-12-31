"""The tool gateway (ADR-0021): between an agent and its tools, it authenticates the agent,
decides each call with the guardrail policy, calls the upstream with its own credentials, and
signs a receipt for every call, whatever the decision. A tool is an HTTP route or a tool of an
MCP server (`mcp_servers`); the agent may call either over HTTP (`POST /tools/{tool}`) or MCP
(`/mcp`), and both go through `invoke`.

Order of a call: authenticate → decide → if a fact the policy asks for is missing, or only an approval,
read it from the system of record and decide again (a fact with `refresh: before_change` is missing for
every call that changes something) → call upstream (unless refused in `enforce`
mode) → record facts from the answer → sign the receipt and write it to the spool → answer the
agent. If the spool cannot be written the gateway stops taking calls: no call may happen without a receipt.

State per session (facts, identity, counters) is kept in memory. What a restart or a second gateway must not
forget is kept in files (remembered.py) or in PostgreSQL (shared_db.py).
"""

import asyncio
import base64
import contextlib
import copy
import hashlib
import hmac
import importlib
import itertools
import json
import logging
import os
import re
import ssl
import stat
import time
from collections import deque
from collections.abc import AsyncIterator, Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal
from functools import cache, partial
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote, unquote, urlsplit
from uuid import UUID, uuid4

import httpx
import httpx2
import mcp_types as types
from agentrel_guardrails import (
    Decision,
    ExecutionContext,
    GuardrailEngine,
    GuardrailPolicy,
    SessionState,
    load_policy,
    pii,
    policy_digest,
)
from agentrel_guardrails import receipts as rc
from agentrel_guardrails.approvals import effective_status
from agentrel_guardrails.engine import UNKNOWN_TENANT, place
from agentrel_guardrails.policy import (
    MOST_RECORDS,
    TAINTS,
    ByLess,
    Lacking,
    ToolPolicy,
    arguments_in,
    placeholders,
)
from agentrel_guardrails.tokens import IssuerKey
from agentrel_guardrails.tokens import issue as issue_token
from agentrel_guardrails.values import same_as
from agentrel_guardrails.vault import Signer, SignerUnavailable, VaultSigner
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agentrel_gateway import earlier
from agentrel_gateway.boundary import BoundaryCheck, closed
from agentrel_gateway.changes import Alone, Change, Changes, InFolder
from agentrel_gateway.config import (
    HEADER,
    PLACEHOLDER,
    ApprovalLookup,
    ConfigError,
    FirstRecord,
    GatewayConfig,
    LookupStatus,
    McpTool,
    Reconcile,
    Route,
    resolve,
)
from agentrel_gateway.earlier import EarlierCalls
from agentrel_gateway.intents import Intents, SecondLooks, Unresolved, can_write
from agentrel_gateway.mcp_client import McpUpstream, Offer, Started, TaskNow, UpstreamError
from agentrel_gateway.metrics import OTHER, Metrics
from agentrel_gateway.pins import for_config as pinned_definitions
from agentrel_gateway.proof import ProofChecker
from agentrel_gateway.remembered import (
    Past,
    Remembered,
    SessionBusy,
    StateUnavailable,
    Store,
    Turn,
)
from agentrel_gateway.room import OWN, Room
from agentrel_gateway.spool import Record, Spool, SpoolError
from agentrel_gateway.stopped import ANSWER_S, StopOrder
from agentrel_gateway.subject import Subject, SubjectRefused, Verifier
from agentrel_gateway.totals import MAX_TRIES, Ledger, Taken, key_of, taken

if TYPE_CHECKING:
    from agentrel_gateway.shared_db import SharedDb

log = logging.getLogger("agentrel_gateway")
_TRACEPARENT = re.compile(r"^[0-9a-f]{2}-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}$")
ATTESTATION_HEADER = "X-Agentrel-Attestation"
# sent to the upstream with each call: the id of the receipt that will record it, for the
# upstream to bind its attestation to (rc.attestation_message)
RECEIPT_ID_HEADER = "X-Agentrel-Receipt-Id"
PREVIEW_CHARS = 200
READ_AT_ONCE = 10  # facts of one call
MAX_ID = 512  # of an id taken from an answer; longer is no id
PREVIEW_PII = ["credit_card", "tr_national_id", "iban", "email", "phone"]
# `_meta` keys of an MCP call, beside `traceparent` (SEP-414); each has a header for HTTP calls
META_SESSION = "agentrel/session_id"
META_TOOL_CALL = "agentrel/tool_call_id"
META_EXECUTION = "agentrel/execution_id"
META_END_USER = "agentrel/end_user"
META_SUBJECT = "agentrel/subject_token"  # who the call is for (ADR-0034); a secret
META_PROOF = "agentrel/subject_proof"  # that the caller holds the token's key
META_TOKEN = "agentrel/token"  # to an enforced MCP server: the gateway's capability token
META_RECEIPT = "agentrel/receipt"  # on the answer to the agent
META_DECISION = "agentrel/decision"


# what a lookup says of a call; `undecided`: it could be read, and does not say it yet; `ruled_out`: not
# done, and it cannot be any more, while the call may have changed something else (ADR-0063); `contested`:
# done, and another change of the same record is still on its way (ADR-0064)
Found = Literal["committed", "not_committed", "ruled_out", "contested", "unsure", "undecided"]


@dataclass(frozen=True)
class FirstRead:
    """What the record that the tool itself writes said when it was read after a call (ADR-0067)."""

    tool: str
    # whether it has what the call asked for. It can have had that before, so it does not say who wrote it.
    # None: it could not be read
    shows: bool | None = None
    evidence: dict[str, Any] | None = None  # for the receipt; None when nobody asked
    same: bool = False  # the tool itself writes the record that decides, and that one has been read


@dataclass(frozen=True)
class Looked:
    """What came of looking one call up."""

    found: Found
    first: FirstRead | None = None  # only where the tool has a `first_record`, and the work was not done
    half_done: bool = False
    signed: bool = False


def _unknown(receipt: dict[str, Any], why: str, started: float) -> None:
    """The call was sent and no answer came back: it may have taken effect upstream."""
    said = f"{why}; outcome unknown: no answer after the call was sent"
    receipt["reason"] = said[:1000]
    receipt["upstream"] = {
        "status": None,
        "latency_ms": int((time.monotonic() - started) * 1000),
        "result_digest": None,
        "attestation": None,
        "unknown": True,
    }


_UPSTREAM_ERRORS = {
    "timeout": (504, "upstream_timeout", "upstream timeout"),
    "unreachable": (502, "upstream_unreachable", "upstream unreachable"),
    "auth": (502, "upstream_auth", "upstream authorization failed"),
    "protocol": (502, "upstream_protocol", "upstream protocol error"),
    "too_large": (502, "upstream_too_large", "upstream answer too large"),
    "asked": (422, "question_not_passed", "the tool asked for something that this caller cannot give"),
}


# the errors above whose message can hold what the MCP server said
_WITH_ITS_TEXT = {code: said for _, code, said in (_UPSTREAM_ERRORS["auth"], _UPSTREAM_ERRORS["protocol"])}
TEXT_HELD = "its own text is not passed on, it is not established whose record it is about"

# instead of an answer that the tool's own record contradicts (ADR-0067)
CONTRADICTED = "the tool's own answer is not passed on: the record that it writes does not show what it says"


class TooLarge(httpx.HTTPError):
    """The upstream answered with more than `max_response_bytes`: only its status is known."""

    def __init__(self, response: httpx.Response, limit: int) -> None:
        super().__init__(f"the tool's answer is larger than {limit} bytes")
        self.response = response


class _BadPath(KeyError):
    """An argument that would change which address a route calls."""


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


def signing_key(config: GatewayConfig) -> Signer:
    """The configured key. Raises KeyFileError, ConfigError and OSError (`SignerUnavailable`)."""
    if (v := config.signing.vault) is None:
        assert config.signing.key_file is not None
        return load_signing_key(config.path(config.signing.key_file))
    try:
        return VaultSigner(
            v.url,
            v.key,
            key_version=v.key_version,
            token=resolve(v.token) if v.token else None,
            token_file=config.path(v.token_file) if v.token_file else None,
            mount=v.mount,
            namespace=v.namespace,
            allow_http=v.allow_http,
            ca_file=config.path(v.ca_file) if v.ca_file else None,
        )
    except ValueError as exc:
        raise ConfigError(f"signing: {exc}") from exc


def _shared_db(config: GatewayConfig, policy: GuardrailPolicy) -> "SharedDb | None":
    if config.shared_db is None:
        return None
    try:
        from agentrel_gateway.shared_db import SharedDb
    except ImportError as exc:
        raise ConfigError("shared_db needs psycopg: install agentrel-gateway[postgres]") from exc
    changes = any(look.status is not None for look in config.looked_up)
    return SharedDb(resolve(config.shared_db), config.agent, policy, config.session_idle_s, changes=changes)


def _token_key(config: GatewayConfig) -> IssuerKey | None:
    if config.token_key_file is not None:
        return load_signing_key(config.path(config.token_key_file))
    raw = resolve(config.token_key).encode() if config.token_key else None
    if raw is not None and len(raw) < 16:
        # without a key critical calls would go out with no token, and nobody would be told
        raise ConfigError("token_key is shorter than 16 bytes")
    return raw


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
    used: float = 0.0  # the gateway's clock, at the last call
    subject: Subject | None = None  # the first user a token named; a session has one
    user: str | None = None  # the same as a keyed hash, which a restart does not forget
    known: bool = True  # False: what it did before a restart cannot be read
    # by tool and idempotency key: the facts read anew for a call that was let out. Its retry is about the
    # same thing, and by then they may show what the first try did
    decided_with: dict[str, dict["Spot", Any]] = field(default_factory=dict)
    # by the same: True if the tool answered that it did it, False if only that it accepted it
    carried_out: dict[str, bool] = field(default_factory=dict)

    def is_asked(self, call: str, what: str) -> None:
        """A tool asked something back. The oldest is given up when there are too many: its answer is then
        refused, and the tool can ask again."""
        for old in list(self.guard.asked)[: 1 - OPEN_QUESTIONS]:
            del self.guard.asked[old]
        self.guard.asked[call] = what

    def past(self) -> Past:
        return Past(self.guard, self.user, self.known)


@dataclass
class Answer:
    status: int
    body: bytes
    headers: dict[str, str]


def _json_body(status: int, payload: dict[str, Any], **headers: str) -> Answer:
    return Answer(status, json.dumps(payload).encode(), {"content-type": "application/json", **headers})


def _error(status: int, code: str, message: str) -> Answer:
    return _json_body(status, {"error": {"code": code, "message": message}})


def _not_with(token: str | None, headers: Mapping[str, str], what: str) -> Answer | None:
    if token is None:
        return _error(404, "not_found", f"this gateway has no `{what}`")
    scheme, _, given = headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(given.strip().encode(), token.encode()):
        return _error(401, "unauthenticated", f"unknown token for `{what}`")
    return None


@dataclass
class Outcome:
    """What became of one call, before it is put into HTTP or MCP terms. Exactly one of
    `error` (the gateway's own: status, code, message), `refusal` (the guardrail's), `answer`
    (an HTTP route's), `result` (an MCP tool's) or `question` (what it wants to know first) is set."""

    decision: str | None = None
    receipt_id: str | None = None
    error: tuple[int, str, str] | None = None
    refusal: dict[str, Any] | None = None
    answer: Answer | None = None
    result: types.CallToolResult | None = None
    question: types.InputRequiredResult | None = None
    task: dict[str, Any] | None = None  # work the tool has started and not finished: how to ask for it
    headers: Mapping[str, str] = field(default_factory=httpx.Headers)  # the upstream's; not passed on
    # nothing in a good answer shows that the work is done. Not set when the tool itself said 202
    open: bool = False
    note: str | None = None  # what the agent's model has to know and the tool's answer does not say

    def http(self) -> Answer:
        if self.error is not None:
            a = _error(*self.error)
        elif self.refusal is not None:
            a = _json_body(403, {"error": self.refusal})
        elif self.answer is not None:
            a = self.answer
        else:
            assert self.result is not None  # an MCP tool's result, as MCP gives it
            status = 202 if self.open else 200
            a = _json_body(status, result_json(self.result), **{"x-agentrel-protocol": "mcp"})
        if self.receipt_id:
            a.headers.update(
                {"x-agentrel-receipt": self.receipt_id, "x-agentrel-decision": str(self.decision)}
            )
        if self.note:
            a.headers["x-agentrel-note"] = self.note
        if self.error is not None and self.error[1] == "too_many_calls":
            a.headers["retry-after"] = "1"
        return a


def _refusal(
    outcome: str, rule: str | None, reason: str, approval_request: dict[str, Any] | None = None
) -> Outcome:
    return Outcome(
        refusal={
            "code": "guardrail",
            "outcome": outcome,
            "rule": rule,
            "reason": reason,
            "approval_request": approval_request,
        }
    )


def _wire(result: types.Result) -> dict[str, Any]:
    return result.model_dump(mode="json", by_alias=True, exclude_none=True)


def result_json(result: types.CallToolResult) -> dict[str, Any]:
    return _wire(result)


def _result_digest(result: types.CallToolResult | types.InputRequiredResult) -> str:
    """Of the result as the server sent it, without `_meta` (which carries no result)."""
    body = {k: v for k, v in _wire(result).items() if k != "_meta"}
    return "sha256:" + hashlib.sha256(rc.jcs(body)).hexdigest()


def _result_payload(result: types.CallToolResult) -> Any:
    """What the observer reads from an MCP result: its structured content, else its JSON text."""
    if result.structured_content is not None:
        return result.structured_content
    for c in result.content:
        if isinstance(c, types.TextContent):
            try:
                return json.loads(c.text)
            except ValueError:
                return None
    return None


STOPPED = "receipts cannot be written right now: this call was not made"
ALREADY_DONE = "already done, and not again now: an earlier call with this idempotency key was carried out"
ACCEPTED = "the tool accepted the call and has not said that it is done: the system of record is asked"
RECORD_DECIDES = "the tool answered, and only the system of record says whether the work is done"
CONTESTED = "done, and another change of the same record has had no answer yet: the system of record is asked"
UNSURE = "done, and whether another change of the same record is open cannot be read: it is asked later"
NOT_SHOWN = "the tool's answer does not show that the work is done"
NOT_DONE = "the tool's answer says that it did not do it"
STARTED = "the tool has started the work and has not said that it is done: it is asked again"
ASKED = "the tool asked a question and did nothing yet"
ASKED_NOBODY = "the tool asked for something that this caller cannot give, and did nothing"
OPEN_QUESTIONS = 100  # of one session
# an answer that is no answer to a question of this call (ADR-0069)
NO_QUESTION = (
    "this answer belongs to no open question of this call. Its agent, its session, its arguments or the "
    "tool's state are not the same, or it was used already. Nothing was done. Send the call without an "
    "answer, and the tool can ask again"
)
# What the agent is told beside the tool's answer, for its model to read. A code alone does not reach a model,
# and the body reads like a success: 10 of 10 customers were told "I've refunded" when it was only accepted
# (ADR-0051), and "changed" after an empty answer (ADR-0054)
SAY_ACCEPTED = (
    "The tool accepted this call (HTTP 202). It has not said that the work is done, and it can still fail."
)
SAY_NOT_SHOWN = "The tool answered this call, but its answer does not show that the work is done."
SAY_STARTED = "The tool has started this work. It is not done yet, and it can still fail."
SAY_WAITS = f"{SAY_STARTED} It waits for an answer from its user, and that cannot be given here."
# Whose answer is missing has to be in it. Told of "something of its caller", 2 of 9 agents did the same with
# another tool, and only 1 told its user that a confirmation is missing (docs/research/ask-and-wait-model.md)
SAY_ASKS_USER = (
    "Nothing was done. The tool does this only after it has asked the user, and its question cannot be shown "
    "here. The user has not agreed to it yet."
)
SAY_ASKS = "Nothing was done. The tool first wants something of its caller that cannot be given here."
SAY_DECLINED = (  # of the gateway, not of the answer: that one can say "kept", and the model can read it
    "The user did not agree to what the tool asked. This gateway cannot tell from the tool's answer whether "
    "anything was done."
)
# What the gateway found when it looked by itself. It names the lookup: a model that has read two records
# takes "the system of record" for the wrong one, and tells the user what that one said before (ADR-0066)
_READ = "The system of record was read after this call, with {lookup}"
SAY_RECORD = {
    "committed": f"{_READ}: it shows that the work is done.",
    "not_committed": f"{_READ}: it shows that the work was not done.",
    "ruled_out": f"{_READ}: the work was not done, and the record rules it out now. The call may have "
    "changed something else. Making it again does not help.",
    "contested": "The work is done now. Another call that asked for something else in the same record has "
    "had no answer yet, and can still arrive and replace it. So it is not certain that it stays like this.",
    "unsure": "The work is done now. Whether another call has asked for something else in the same record "
    "cannot be read right now, so it is not certain that it stays like this.",
    "undecided": f"{SAY_NOT_SHOWN} {_READ}, and does not show it yet.",
}
# the same, when the tool's own answer had shown the change (ADR-0066)
_DIFFER = (
    "The tool's own answer says that the change was made, so it is half done: the two do not agree now, and "
    "a person has to put that right."
)
_NOT_DONE = {  # what stands before and after what is known of the first record
    "not_committed": (SAY_RECORD["not_committed"], ""),
    "ruled_out": (
        f"{_READ}: the work was not done, and the record rules it out now.",
        " Making it again does not help.",
    ),
}
SAY_HALF_DONE = {k: f"{before} {_DIFFER}{after}" for k, (before, after) in _NOT_DONE.items()}
# the same, when the record that the tool itself writes was read too (ADR-0067). By what it shows, and whether
# the tool had said that it made the change. What a record shows it may have shown before the call
SAY_FIRST = {
    (True, True): "{first} shows what the call asked for, and {lookup} does not. So it is half done, and a "
    "person has to put that right.",
    (False, True): "The tool's own answer says that the change was made, but {first} was read after the call "
    "and does not show it.",
    (False, False): "{first} was read after the call too, and does not show the change either.",
    (None, True): "Only the tool's own answer says that the change was made: {first} could not be read. As "
    "far as is known it is half done, and a person has to put that right.",
    (None, False): "{first} could not be read, so it is not known whether the call changed anything there.",
}
SAY_FIRST[True, False] = SAY_FIRST[True, True]
# the tool itself writes the record that decides, so there is nothing else that it could have changed
SAY_SAME = " The tool's own answer says that the change was made, and this record does not show it."


def say_record(
    outcome: Found, lookup: str, half_done: bool = False, first: FirstRead | None = None, said: bool = False
) -> str:
    """What the agent is told after the gateway has read the record with the tool `lookup`. `said`: the tool's
    own answer had shown the change."""
    if first is None or outcome not in _NOT_DONE:
        return (SAY_HALF_DONE if half_done else SAY_RECORD)[outcome].format(lookup=lookup)
    before, after = _NOT_DONE[outcome]
    also = (SAY_SAME if said else "") if first.same else f" {SAY_FIRST[first.shows, said]}"
    text = f"{before}{also}{after}"
    return text.format(lookup=lookup, first=first.tool)


AGENT_STOPPED = "agent_stopped"  # the rule in the receipt of a call that was refused for it (ADR-0056)
SAY_STOPPED = (  # for the model as well: it says what is true of this call, and not why somebody did it
    "a person stopped this agent. This call was not made. No tool call goes out until a person lets the "
    "agent go on, so trying again does not help"
)
NOT_WRITTEN = "it could not be written before"
NO_SIGNER = "receipts cannot be signed right now"
# calls looked up at the same time: with 8 they were done no sooner, and other calls waited longer
LOOKUPS = 4
STATE_S = 2.0  # how old an answer about the shared sessions may be
AGAIN_RETRY_S = 60.0  # a second look that could not be made
COPIES_S = 2.0  # how long an agent waits for what the other copies know, after its tool has answered
LOOKED_AT_LATE_S = 86_400.0  # a second look can be late: the record was away, or the gateway
_SENT = (
    "the call was sent, and its receipt cannot be {} right now: look up what became of it, "
    "or try again later with the same idempotency key"
)
SENT_UNSIGNED, SENT_UNWRITTEN = _SENT.format("signed"), _SENT.format("written")


class NoSignature(SpoolError):
    """There is no receipt yet: the key's service is away. The gateway goes on once it is back."""


@dataclass
class Unsigned:
    """A call that was decided, and mostly made, while its receipt could not be signed or written."""

    body: dict[str, Any]
    session: Session
    receipt_id: UUID
    since: float
    why: str


def _digest_of_body(content: bytes) -> str:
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


class _StoppedMeanwhile(Exception):
    """The agent was stopped after its call was allowed and before it left."""


class ToolGateway:
    def __init__(
        self,
        config: GatewayConfig,
        *,
        upstream_transport: httpx.AsyncBaseTransport | None = None,
        platform_transport: httpx.AsyncBaseTransport | None = None,
        mcp_transport: httpx2.AsyncBaseTransport | None = None,
        subject_transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.config = config
        self.upstream_transport, self.platform_transport = upstream_transport, platform_transport
        self.token_key = _token_key(config)
        self.engine = GuardrailEngine(
            load_policy(config.path(config.policy).read_text()), token_key=self.token_key
        )
        self.policy_digest = policy_digest(self.engine.policy)
        self._facts_make_sense()
        self.credentials = {resolve(a.token): a for a in config.agents}
        self.shared_db = _shared_db(config, self.engine.policy)
        self.subjects = None
        if (users := config.subject) is not None:
            folder = config.path(config.shared_dir or config.spool_dir) / "proofs"
            proofs = (
                ProofChecker(users.proof, [*users.algorithms], folder, self.shared_db)
                if users.proof
                else None
            )
            self.subjects = Verifier(users, config.path, subject_transport, proofs)
        if self.subjects is None and (
            never := [n for n, t in self.engine.policy.tools.items() if t.subject == "verified" or t.scopes]
        ):
            raise ConfigError(
                f"the policy asks for a verified user ({', '.join(never)}): configure `subject`"
            )
        self.upstream_headers = {
            name: {h: resolve(v) for h, v in u.headers.items()} for name, u in config.upstreams.items()
        }
        self.platform_key = resolve(config.platform.api_key) if config.platform else None
        pins = pinned_definitions(config)
        self.mcp = {
            name: McpUpstream(
                name,
                server,
                config.path,
                mcp_transport,
                pins[name] if pins else None,
                config.max_response_bytes,
            )
            for name, server in config.mcp_servers.items()
        }
        # each MCP tool the agent may call: its server and options
        self.mcp_tools: dict[str, tuple[McpUpstream, McpTool]] = {
            tool: (self.mcp[name], opts)
            for name, server in config.mcp_servers.items()
            for tool, opts in server.tools.items()
        }
        if free := self.no_rule()["tools"]:
            log.warning(
                "the agent may call %s as it likes: they have no rule about what a call does or how often it "
                "is made, and no approval. The policy can have `approval`, `constraints` or `rate_limit`",
                ", ".join(free),
            )
        self._says_what_it_touches()
        for one in self.lacking():
            if one.others:
                log.warning(
                    "%s takes %s and nothing asks whose it is: the policy has no `%s` for it there, and "
                    "it has for %s",
                    one.tool,
                    one.arg,
                    "` and no `".join(one.rules),
                    ", ".join(one.others),
                )
        self._says_what_is_never_found()
        if loose := self.not_closed():
            log.warning(
                "a call may name a second record under a name that nobody looks at, such as `Order_ID` "
                "beside `order_id`: %s. Give these tools `arguments` with `additionalProperties: false`, "
                "also inside an argument that is an object",
                ", ".join(f"{tool} ({', '.join(p or 'the call itself' for p in at)})" for tool, at in loose),
            )
        for less in self.told_by_less():
            log.warning(
                "nothing in the policy says that %s belongs to what makes one %s, and %s cannot be called "
                "without it: if each has one of the same name, give the object an `id` with every part",
                ", ".join(less.beside),
                less.object,
                ", ".join(less.tools),
            )
        if unsaid := [tool for tool, why in self.touch_nothing() if why is None]:
            log.warning(
                "%s: the policy says `touches: {}`, that no argument names one of its `objects`, and not "
                "why. A tool that has another name for it says the same. Look at each, and write "
                "`touches_nothing: <why>` beside it, or what it touches",
                ", ".join(unsaid),
            )
        self.observer = _load_observer(config.observer)
        self.boundary = BoundaryCheck(self, config.boundary) if config.boundary else None
        self.probe_token = resolve(config.boundary.token) if config.boundary else None
        if self.probe_token is not None and self.probe_token in self.credentials:
            raise ConfigError("boundary.token is an agent's credential: the agent could say what it likes")
        self.metrics = Metrics()
        self.metrics_token = resolve(config.metrics.token) if config.metrics else None
        if self.metrics_token is not None and self.metrics_token in self.credentials:
            raise ConfigError("metrics.token is an agent's credential")
        each = {name: u.max_calls for name, u in config.upstreams.items()}
        each |= {self._server_name(name): m.max_calls for name, m in config.mcp_servers.items()}
        self.room = Room(config.max_calls, each)
        self.intents = Intents(config.path(config.spool_dir))
        self.unresolved = Unresolved(config.path(config.spool_dir))
        self.again = SecondLooks(config.path(config.spool_dir))
        self._reconciling = asyncio.Lock()
        self._looking_again = asyncio.Lock()
        self._looked: dict[str, float] = {}  # call receipt id: when it was looked up last
        # calls that are listed as unresolved before their receipt is signed
        self._in_call: set[str] = set()
        # those of this process that wait for a last look at their first record (`_settling`)
        self._waiting: set[str] = set()
        self._not_followed: set[str] = set()  # tools that were named in the log for it
        self.spool = Spool(config.path(config.spool_dir), before_compact=self.intents.forget)
        seq, prev = self.spool.head()
        key = signing_key(config)
        self.chain = rc.ReceiptChain(config.gateway_id, config.signing.key_id, key, seq=seq, prev=prev)
        for name, tool in self.engine.policy.tools.items():
            # the keys a session used are kept on disk
            if tool.idempotency is not None and tool.idempotency.key_arg in self._secret_args(name):
                raise ConfigError(f"tool {name!r}: its idempotency key cannot be a secret argument")
        self.remembered = Remembered(
            config.path(config.shared_dir or config.spool_dir),
            self.engine.policy,
            config.session_idle_s,
            shared=config.shared_dir is not None,
        )
        self.store: Store = self.shared_db or self.remembered
        self.changes: Changes = Alone()
        self.strangers: set[tuple[str, str]] = set()  # who hands work to whom without the session, once each
        # end users in receipts: hashed with a key, so an e-mail address or number cannot be guessed
        if config.user_key:
            secret = resolve(config.user_key).encode()
        else:
            assert isinstance(key, Ed25519PrivateKey)  # the config asks for a user_key otherwise
            secret = key.private_bytes_raw()
        if len(secret) < 16:
            raise ConfigError("user_key is shorter than 16 bytes")
        self._user_key = hmac.digest(secret, b"agentrel end user", "sha256")
        # and customers in the totals: this one outlives a new signing key
        self._totals_key = hmac.digest(secret, b"agentrel totals", "sha256")
        if self.engine.policy.totals and not config.user_key:
            self._totals_key = self.remembered.secret()
        if config.shares:
            between = hmac.digest(secret, b"agentrel changes", "sha256")
            self.changes = InFolder(self.remembered, between)
            if self.shared_db is not None:
                from agentrel_gateway.shared_db import InDb

                self.changes = InDb(self.shared_db, between)
        # calls that were refused because of a total, by this process, to be shown beside it
        self.over = {name: Ledger(t.per) for name, t in self.engine.policy.totals.items()}
        self.earlier = EarlierCalls(self)
        self.recovered = self._recover()
        self.earlier.recall(self.unresolved.all())
        for left in self.unresolved.all():  # sent before the gateway stopped
            if "settling" in left:  # what became of it is known, only its first record is read once more
                continue
            if isinstance(self.changes, Alone) and (known := self._on_its_way(left["receipt_id"], left)):
                self.changes.held[known[0].call] = known  # the copies still have what was told before it left
            self.again.remove(left["receipt_id"])  # shown to be done, and not signed: it is looked up anew
        self._start()
        self.lock = asyncio.Lock()
        self.broken: str | None = None  # why nothing can be written. It is tried again (`write_again`)
        self.no_signer: str | None = None  # why the last receipt or checkpoint could not be signed
        # signed before anything else when that is possible again. Their intents are on disk meanwhile.
        # Bounded: no new call is taken, so only those under way when it began can come in
        self.unsigned: deque[Unsigned] = deque()
        self.unlisted: dict[str, dict[str, Any]] = {}  # those of them still to be listed as unresolved
        # one session per agent credential and session id: an id the agent picks is not a
        # boundary, so another credential sending it starts its own session
        self.sessions: dict[tuple[str, str], Session] = {}
        self.clock = time.monotonic
        self._asking = asyncio.Lock()
        self._there = (-STATE_S, True)  # when the shared sessions were asked for, and whether they were there
        self.stop = StopOrder(config.path(config.spool_dir))
        self.under_way: set[str] = set()  # calls that left, until their receipt is signed
        self.told_stop: dict[str, Any] | None = None  # what the last checkpoint said about the stop
        self.told: dict[str, list[str]] = {}  # the changed tools the last checkpoint named
        self.rejected = 0  # envelopes the platform refused (logged, dropped from the spool)

    def _facts_make_sense(self) -> None:
        policy = self.engine.policy
        for path, source in self.config.facts.items():
            asking = [
                name
                for name, t in policy.tools.items()
                if any(_under(path, f) for f in t.facts())
                or any(_binds(path, b.rule.fact.split(".")) is not None for b in policy.bound(name))
            ]
            if not asking:
                raise ConfigError(f"fact {path!r}: no rule of the policy asks for it")
            self._only_reads(f"fact {path!r}", source.tool)
            if source.refresh == "never":
                continue
            for name, t in policy.tools.items():
                # `orders.{id}` beside `orders.{order_id}`: the same facts, which nobody would read again
                left = [
                    f
                    for f in t.facts()
                    if _alike(path, f) and not any(_under(p, f) for p in self.config.facts)
                ]
                if t.acts() and left:
                    raise ConfigError(
                        f"fact {path!r}: {name!r} asks for {left[0]!r}, which its `refresh` does not cover: "
                        "give that path a source too"
                    )
            for name in asking:
                route = self.config.tools.get(name)
                if policy.tools[name].labels is None and not (
                    policy.tools[name].critical or (route is not None and route.method == "GET")
                ):
                    raise ConfigError(
                        f"fact {path!r}: `refresh` needs to know whether {name!r} changes something, "
                        "and the policy does not say it with `labels`"
                    )
        specs: dict[str, Route | McpTool] = {**self.config.tools}
        for server in self.config.mcp_servers.values():
            specs |= server.tools
        self._say_what_stays_old(specs)
        self._say_what_counts_as_done(specs)
        for name, spec in specs.items():
            if spec.reconcile is not None:
                self._only_reads(f"tool {name!r}: reconcile", spec.reconcile.tool)
            if isinstance(spec.first_record, FirstRecord):
                self._only_reads(f"tool {name!r}: first_record", spec.first_record.tool)

    def _say_what_stays_old(self, specs: Mapping[str, Route | McpTool]) -> None:
        """`refresh` is off unless somebody turns it on. Until then an order that was refunded elsewhere is
        still worth its old amount here. Who has written `refresh: never` knows that. Only what a condition
        compares is named: whose an order is seldom changes, and nobody reads a warning for every tool."""
        settled = [
            p
            for p, s in self.config.facts.items()
            if s.refresh == "before_change" or "refresh" in s.model_fields_set
        ]
        for name, t in self.engine.policy.tools.items():
            spec = specs.get(name)
            changes = t.acts() or (t.labels is None and isinstance(spec, Route) and spec.method != "GET")
            compared = {c.fact for c in t.conditions() if c.fact}
            old = sorted(f for f in compared if not any(_under(p, f) for p in settled))
            if spec is not None and changes and old:
                log.warning(
                    "%s changes something and is decided with %s as the session read it first, however long "
                    "ago: give `facts` a source with `refresh: before_change` (or `never`, if that is meant)",
                    name,
                    ", ".join(old),
                )

    def _say_what_counts_as_done(self, specs: Mapping[str, Route | McpTool]) -> None:
        """What an agent hears as done goes by the tool's answer, unless `decides` says that the record does.
        Who has written `decides`, also `false`, knows that. A tool is in one of the two lines at most. The
        tools that are done with any answer are in every checkpoint too: a log is read by few."""
        by_any_answer, unread, by_its_answer, not_labelled = [], [], [], []
        first_not_said = []
        for name, t in self.engine.policy.tools.items():
            spec = specs.get(name)
            if spec is None or isinstance(spec, Route) and spec.method == "GET":
                continue  # neither `answer` nor `decides` is for a lookup
            if not t.acts() and t.labels is not None:
                continue
            record = spec.reconcile
            said = record is not None and "decides" in record.model_fields_set
            if record is not None and record.decides:
                if spec.first_record is None and record.can_say_no:
                    first_not_said.append(name)
                continue
            if not t.acts() and not isinstance(spec, Route):  # nobody has said whether it changes something
                if spec.answer is None:
                    not_labelled.append(name)
                continue
            if spec.answer is None:
                by_any_answer.append(name)
                if record is not None and not said:
                    unread.append(name)
            elif record is not None and not said:
                by_its_answer.append(name)
        self.work_not_shown = {
            "tools": sorted(by_any_answer),
            "not_labelled": sorted(not_labelled),
            "first_not_said": sorted(first_not_said),
        }
        if first_not_said:
            log.warning(
                "when the record that decides says that the work of %s was not done, only the tool's own "
                "word says whether something else was changed: name with `first_record` the record that the "
                "tool itself writes, or say `first_record: same` if it is the one that decides",
                ", ".join(sorted(first_not_said)),
            )
        if by_any_answer:
            also = f". The record under `reconcile` is not read then: {', '.join(sorted(unread))}"
            log.warning(
                "any good answer counts as done work for %s, also an empty one: say with `answer` what it "
                "has when the work is done, or with `decides: true` that the record under `reconcile` says "
                "it%s",
                ", ".join(sorted(by_any_answer)),
                also if unread else "",
            )
        if by_its_answer:
            log.warning(
                "once the answer of %s shows the work, the record under `reconcile` is not read: if the next "
                "step goes by another record, say `decides: true` (or `false`, if the answer is enough)",
                ", ".join(sorted(by_its_answer)),
            )

    def no_rule(self) -> dict[str, list[str]]:
        """`receipts.NoRule`. A route's method says what it does, of an MCP tool its labels and its server do.
        That a server says its tool only reads is not taken for an answer: it is the one to be watched."""
        free, not_labelled, said_to_read = [], [], []
        for name, t in sorted(self.engine.policy.tools.items()):
            if (spec := self._spec(name)) is None:
                continue
            by_server = None if isinstance(spec, Route) else self.mcp_tools[name][0].says_it_changes(name)
            if t.labels is not None and not t.acts() and by_server:
                said_to_read.append(name)
            if self.engine.policy.has_a_rule(name):
                continue
            by_method = spec.method != "GET" if isinstance(spec, Route) else None
            if t.acts() or t.labels is None and (by_method or by_server):
                free.append(name)
            elif t.labels is None and by_method is None:
                not_labelled.append(name)
        return {"tools": free, "not_labelled": not_labelled, "said_to_read": said_to_read}

    def _takes(self, tool: str) -> tuple[set[str], bool]:
        """The arguments of a tool that the policy need not know of, by their paths, and whether these and the
        policy's are all of them: those in a route's path and query, or in what the MCP server says."""
        by_policy = bool(arguments_in(self.engine.policy.tools[tool].arguments))
        if (route := self.config.tools.get(tool)) is not None:
            named = {*PLACEHOLDER.findall(route.path), *route.query.values()}
            return named, by_policy or route.body == "none"
        said = self.mcp_tools[tool][0].takes(tool)
        return arguments_in(said), by_policy or said is not None

    def lacking(self) -> list[Lacking]:
        """The tools that take an argument by which others are asked whose record it is, and are not."""
        there = [name for name in self.engine.policy.tools if self._spec(name) is not None]
        return [
            x for x in self.engine.policy.lacking({n: self._takes(n)[0] for n in there}) if x.tool in there
        ]

    def not_closed(self) -> list[tuple[str, list[str]]]:
        """The tools that touch an object and may be called with a name the policy does not know, and where.
        Only the policy's own schema counts: it is the one that a call is held to here."""
        return [x for x in self.engine.policy.not_closed().items() if self._spec(x[0]) is not None]

    def told_by_less(self) -> list[ByLess]:
        """The objects of which more than the policy says may say which one is meant: what most tools
        that name one demand beside it, and what a fact about one is read with here and not kept by."""
        policy = self.engine.policy
        schemas: dict[str, dict[str, Any]] = {}
        for name in policy.tools:
            if (route := self.config.tools.get(name)) is not None:
                inside = PLACEHOLDER.findall(route.path)
                schemas[name] = {"properties": {n: {} for n in inside}, "required": inside}
            elif name in self.mcp_tools:
                schemas[name] = self.mcp_tools[name][0].takes(name) or {}
        found = {x.object: (set(x.beside), set(x.tools)) for x in policy.told_by_less(schemas)}
        for name in policy.tools:
            for b in policy.bound(name):
                for path, source in self.config.facts.items():
                    if _binds(path, b.rule.fact.split(".")) is None:
                        continue
                    kept = placeholders(path) | policy.accounted_for(name)
                    if more := set((source.args or {}).values()) - kept:
                        beside, tools = found.setdefault(b.object, (set(), set()))
                        beside |= more
                        tools.add(source.tool)
        return [ByLess(kind, *(tuple(sorted(x)) for x in both)) for kind, both in sorted(found.items())]

    def touch_nothing(self) -> list[tuple[str, str | None]]:
        """The tools that say they name none of the policy's objects, each with why, or None."""
        return [x for x in self.engine.policy.touch_nothing().items() if self._spec(x[0]) is not None]

    def nobody_asks(self) -> dict[str, Any]:
        """`receipts.NobodyAsks`."""
        policy, lacking = self.engine.policy, self.lacking()
        # what they take is not known, so it is not known either whether something is lacking. With `objects`
        # the policy has said it, and a call that shows otherwise is refused
        asks = [n for n in policy.tools if policy.asks_whose(n)]
        unknown = [
            n
            for n in sorted(policy.tools)
            if asks and not policy.objects and n not in asks
            if self._spec(n) is not None and not self._takes(n)[1]
        ]
        named = [{"tool": x.tool, "arg": x.arg[:200], "rules": [*x.rules]} for x in lacking]
        loose = [
            {"tool": tool, "places": [p[:200] for p in at[: rc.MOST_PLACES]]}
            for tool, at in self.not_closed()
        ]
        out = {"lacking": named[: rc.MOST_LACKING], "not_known": unknown, "not_closed": loose}
        less = [
            {
                "object": x.object,
                "beside": [n[:200] for n in x.beside[: rc.MOST_PLACES]],
                "tools": [*x.tools],
            }
            for x in self.told_by_less()
        ]
        none = [{"tool": tool} | ({"why": why} if why else {}) for tool, why in self.touch_nothing()]
        return out | ({"told_by_less": less} if less else {}) | ({"touches_nothing": none} if none else {})

    def _says_what_it_touches(self) -> None:
        """The policy knows only the arguments it names itself. A route's path, and an MCP tool that a person
        has read, can show one that it says nothing about."""
        policy = self.engine.policy
        for name in policy.tools if policy.objects else ():
            takes = self._takes(name)[0] if self._spec(name) is not None else ()
            if why := policy.not_said(name, takes):
                raise ConfigError(why)

    def _says_what_is_never_found(self) -> None:
        """A rule about a record that no call can name does not load, by the policy's own `arguments`. What an
        MCP server says of its tool is only said: a call is not held to that here."""
        for name, t in self.engine.policy.tools.items():
            said = self.mcp_tools[name][0].takes(name) if name in self.mcp_tools else None
            for fact, arg in t.never_found(said):
                log.warning(
                    "%s: by what its server says, %s is never one id, so no call can say the record of %s",
                    name,
                    arg,
                    fact,
                )

    def _only_reads(self, what: str, tool: str) -> None:
        """The gateway calls it by itself. A route's method says what it does; of an MCP tool only the policy
        says it."""
        if tool in self.config.tools:
            return
        t = self.engine.policy.tools.get(tool)
        acts = t is None or t.labels is None or {"changes_state", "external_comms"} & set(t.labels)
        if t is None or acts or t.critical:
            raise ConfigError(f"{what}: the policy does not say with `labels` that {tool!r} only reads")

    def _spec(self, tool: str) -> Route | McpTool | None:
        if (route := self.config.tools.get(tool)) is not None:
            return route
        return self.mcp_tools[tool][1] if tool in self.mcp_tools else None

    def _server(self, tool: str) -> str:
        if (route := self.config.tools.get(tool)) is not None:
            return route.upstream
        return self._server_name(self.mcp_tools[tool][0].name) if tool in self.mcp_tools else OWN

    def _server_name(self, mcp: str) -> str:
        return f"{mcp} (mcp)" if mcp in self.config.upstreams else mcp

    def _timeout(self, tool: str) -> float:
        """How long the agent has to expect to wait for this tool."""
        if (route := self.config.tools.get(tool)) is not None:
            return self.config.upstreams[route.upstream].timeout_s
        return self.mcp_tools[tool][0].server.timeout_s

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

    def unknown_agent(self, headers: Mapping[str, str]) -> Answer | None:
        """The refusal of a request without a known credential, which needs nothing of its body."""
        if self._credential(headers) is not None:
            return None
        return _error(401, "unauthenticated", "unknown agent credential")

    def _session(self, cred: Any, sid: str) -> Session:
        now = self.clock()
        idle = self.config.session_idle_s
        for key in [k for k, s in self.sessions.items() if now - s.used > idle]:
            del self.sessions[key]
            if self.shared_db is None:  # it forgets by its own clock (`sweep`)
                self.remembered.forget(*key)
        key = (cred.credential_id, sid)
        session = self.sessions.get(key)
        if session is None:
            # shared, it is read each time a call is decided (`_turn`)
            past = Past() if self.config.shares else self.remembered.load(*key)
            session = Session(sid, guard=past.guard, user=past.user, known=past.known)
            self.sessions[key] = session
        elif self.shared_db is None:
            self.remembered.used(*key)
        session.used = now
        return session

    @contextlib.asynccontextmanager
    async def _turn(self, cred: Any, session: Session) -> AsyncIterator[Turn]:
        """The session as every gateway knows it, for as long as it takes to decide and `_keep` it. Nothing
        else is awaited inside. Raises SessionBusy or StateUnavailable, and then no call may go out and the
        session did nothing."""
        before = None
        try:
            async with self.store.turn(cred.credential_id, session.id) as turn:
                if (past := turn.past) is not None:
                    g, now = session.guard, past.guard
                    # what this gateway knows is there too, unless another one found the session idle
                    calls, keys = {**g.calls, **now.calls}, {**g.idempotency, **now.idempotency}
                    counted = {**g.counted, **now.counted}
                    # an open question only as it is written there: one that was answered is gone
                    taint = {**g.taint, **now.taint}
                    session.guard = SessionState(calls, keys, taint, counted, now.asked, now.later)
                    session.user, session.known = past.user or session.user, session.known and past.known
                before = copy.deepcopy((session.guard, session.user))
                yield turn
        except (StateUnavailable, SpoolError):
            if before is not None:
                session.guard, session.user = before
            raise

    async def _seen_by_others(self, cred: Any, session: Session, subject: Subject | None) -> None:
        """Agents that call under one session id work on one conversation: what one has read may be in what
        it hands to the next, and in the answer it gives back (ADR-0034). What another one reads from now on
        cannot be in this call. Raises StateUnavailable."""
        others = {c.credential_id: c for c in self.credentials.values()}
        del others[cred.credential_id]
        if not others or self.engine.policy.session_risk is None or not session.known:
            return
        if all(label in session.guard.taint for label in TAINTS):
            return
        found = await self.store.others(others, session.id)
        for name, past in found.items():
            for label, tool in past.guard.taint.items():
                session.guard.taint.setdefault(label, tool if " by " in tool else f"{tool} by {name}")
        for name, c in others.items():
            if not subject or not {c.actor, *c.delegates} & set(subject.delegation):
                continue
            pair = (cred.credential_id, name)
            if pair not in self.strangers and name not in found and (name, session.id) not in self.sessions:
                self.strangers.add(pair)
                log.warning(
                    "%s works for %s in a session in which that one made no call here. If it did make calls, "
                    "pass its X-Session-Id on: what it has seen counts only within one session",
                    *pair,
                )

    async def _keep(self, turn: Turn, session: Session, tool: str) -> None:
        """What the session did, before the call goes out. Raises SpoolError."""
        self.engine.saw(tool, session.guard)
        await turn.save(session.past())

    # ------------------------------------------------------------------ totals (ADR-0059)

    def _where(self, tool: str, principal: Mapping[str, str]) -> dict[str, tuple[str, str]]:
        """Each total the tool counts in: its name -> where it is kept, and its period. One that is for each
        customer is left out while nobody knows whose the call is."""
        out: dict[str, tuple[str, str]] = {}
        for name, total in self.engine.policy.totals.items():
            who = principal.get(total.each) if total.each else None
            if tool in total.of and not (total.each and who in (None, "")):
                out[name] = (key_of(name, total, who, self._totals_key), total.per)
        return out

    async def _count(
        self,
        turn: Turn,
        cred: Any,
        session: Session,
        once: str,
        adds: Mapping[str, Decimal],
        found: tuple[float, dict[str, Ledger | None]],
        keys: Mapping[str, tuple[str, str]],
        rid: str,
    ) -> Taken | None:
        """Writes down what the call adds before it goes out, as if it were done: what cannot be counted
        afterwards has to be counted now. Raises SpoolError."""
        now, ledgers = found
        into: dict[str, tuple[str, int, str]] = {}
        until = now
        for name, n in adds.items():
            key, per = keys[name]
            if (ledger := ledgers[key]) is None:  # only in log_only: the policy refuses it otherwise
                continue
            slot = ledger.add(now, n)
            into[key] = (per, slot, format(n, "f"))
            until = max(until, ledger.until(slot))
        if not into:
            return None
        await turn.keep_totals({k: v for k in into if (v := ledgers[k]) is not None})
        if once:
            session.guard.counted[once] = {
                "until": until,
                "tries": [rid],
                "in": {k: list(v) for k, v in into.items()},
            }
        return Taken(cred.credential_id, session.id, once, into)

    def _tried_again(self, cred: Any, session: Session, once: str, rid: str) -> Taken | None:
        """Another try of a call that is counted: what it added stays for as long as one of them may have
        done it. After many nobody keeps track, and it stays."""
        c = session.guard.counted.get(once)
        if c is None or not c["tries"]:
            return None
        c["tries"] = [*c["tries"], rid] if len(c["tries"]) < MAX_TRIES else ["many"] * (MAX_TRIES + 1)
        return Taken(cred.credential_id, session.id, once, {k: tuple(v) for k, v in c["in"].items()})

    async def _give_back(self, entry: Mapping[str, Any] | None, rid: str) -> None:
        """Nothing was done, and that is known: the call does not count. If it cannot be written, the call
        stays counted, which allows less and never more."""
        if entry is None:
            return
        try:
            t = taken(entry)
            here = self.sessions.get((t.credential, t.session))
            async with self.store.turn(t.credential, t.session) as turn:
                past = turn.past or (here.past() if here else self.remembered.load(t.credential, t.session))
                if t.once:
                    c = past.guard.counted.get(t.once)
                    if not past.known or c is None or rid not in c["tries"]:
                        return
                    c["tries"] = [x for x in c["tries"] if x != rid]
                    if here is not None:
                        here.guard.counted[t.once] = c
                    await turn.save(past)
                    if c["tries"]:  # another try may have done it
                        return
                _, ledgers = await turn.totals({k: per for k, (per, _, _) in t.into.items()})
                changed = {}
                for key, (_, slot, n) in t.into.items():
                    if (ledger := ledgers[key]) is not None:
                        ledger.take_back(slot, Decimal(n))
                        changed[key] = ledger
                await turn.keep_totals(changed)
        except (SessionBusy, StateUnavailable, SpoolError, KeyError, TypeError, ValueError) as exc:
            log.warning("call %s did nothing and stays counted: %s", rid, exc)

    async def _totals_now(self) -> list[dict[str, Any]]:
        """For the checkpoint: how much of each total is used, and how often it stopped a call."""
        policy = self.engine.policy.totals
        if not policy:
            return []
        one = {n: key_of(n, t, None, self._totals_key) for n, t in policy.items() if not t.each}
        used = await self.store.sums({key: policy[n].per for n, key in one.items()})
        out = []
        for name, t in policy.items():
            n = used.get(one[name]) if name in one else None
            out.append(
                {
                    "name": name,
                    "max": format(Decimal(str(t.max)), "f"),
                    "per": t.per,
                    "each": t.each,
                    "used": None if n is None else format(n, "f"),
                    "stopped": int(self.over[name].used(time.time())),
                }
            )
        return out

    def _context(
        self, headers: Mapping[str, str], session: Session, meta: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        meta = meta or {}
        trace_id = span_id = None
        if m := _TRACEPARENT.match(_text(meta.get("traceparent")) or headers.get("traceparent", "")):
            trace_id, span_id = m.group(1), m.group(2)
        return {
            "execution_id": _text(meta.get(META_EXECUTION)) or headers.get("x-execution-id") or None,
            "session_id": session.id,
            "trace_id": trace_id,
            "span_id": span_id,
            "tool_call_id": _text(meta.get(META_TOOL_CALL)) or headers.get("x-tool-call-id") or None,
        }

    def _act(self, cred: Any) -> dict[str, Any]:
        return {
            "agent_id": self.config.agent,
            "version_id": cred.version_id,
            "artifact_digest": cred.artifact_digest,
            "credential_id": cred.credential_id,
        }

    def _sub(
        self,
        headers: Mapping[str, str],
        session: Session,
        meta: Mapping[str, Any] | None = None,
        subject: Subject | None = None,
    ) -> dict[str, Any]:
        """Who the receipt says the call was for. A token that verified decides; what the agent
        wrote beside it is not repeated."""
        said = _text((meta or {}).get(META_END_USER)) or headers.get("x-end-user")
        user = subject.sub if subject else said
        hashed = hmac.new(self._user_key, user.encode(), "sha256").hexdigest() if user else None
        out: dict[str, Any] = {
            "end_user": f"hmac-sha256:{hashed}" if hashed else None,
            "tenant": session.tenant or (subject.tenant if subject else None),
        }
        if self.subjects is not None:  # left out otherwise: a platform from before 0034 refuses them
            out["verified"] = subject is not None
        if subject is not None:
            out |= {
                "iss": subject.iss,
                "actor": subject.actor,
                "scope": list(subject.scope),
                "token_digest": subject.digest,
            }
            if subject.key:  # left out otherwise, as below
                out["proof_key"] = subject.key
            if subject.delegation:
                out["delegation"] = list(subject.delegation)
        return out

    def _user(self, subject: Subject) -> str:
        return hmac.new(self._user_key, rc.jcs([subject.iss, subject.sub]), "sha256").hexdigest()

    async def _subject(
        self, cred: Any, headers: Mapping[str, str], meta: Mapping[str, Any], path: str
    ) -> Subject | None:
        """The user the call's token names, None without a token. Raises SubjectRefused."""
        if self.subjects is None:
            return None
        given = [v for v in (meta.get(META_SUBJECT), headers.get("x-subject-token")) if v is not None]
        if not given:
            return None
        if not isinstance(given[0], str) or any(v != given[0] for v in given):
            raise SubjectRefused("subject_token_invalid", "the call has two tokens, or one that is no text")
        proof = meta.get(META_PROOF, headers.get("dpop"))
        return await self.subjects.verify(given[0], cred.actor, *cred.delegates, proof=proof, path=path)

    def _same_user(self, session: Session, subject: Subject | None) -> None:
        """A session is for one user: the first a token named, and the one the system of record
        knows. Checked on every call, so leaving the token out does not end a conflict; a token
        that conflicts does not become the session's."""
        first = session.subject
        if first and subject and (first.iss, first.sub) != (subject.iss, subject.sub):
            raise SubjectRefused("subject_changed", "the session began with another user")
        if subject and not session.known:
            raise SubjectRefused("subject_changed", "whom this session began with cannot be read")
        user = self._user(subject) if subject else None
        if user and session.user and not hmac.compare_digest(user, session.user):  # before a restart
            raise SubjectRefused("subject_changed", "the session began with another user")
        for s in (first, subject):
            if s is None:
                continue
            pairs: list[tuple[str | None, str | None]] = [
                (session.principal.get(k), v) for k, v in s.principal.items()
            ]
            pairs.append((session.tenant, s.tenant))
            if any(known is not None and v is not None and str(known) != v for known, v in pairs):
                raise SubjectRefused(
                    "subject_conflict", "the system of record knows another customer in this session"
                )
        if first is None and subject is not None:
            session.subject, session.user = subject, user

    # ------------------------------------------------------------------ upstream

    def _request(
        self, route: Route, args: Mapping[str, Any], headers: Mapping[str, str], token: str | None
    ) -> tuple[str, str, dict[str, Any], dict[str, str], Any]:
        up = self.config.upstreams[route.upstream]

        def fill(m: re.Match[str]) -> str:
            if args.get(m.group(1)) in (None, ""):
                raise KeyError(m.group(1))
            return quote(str(args[m.group(1)]), safe="")

        path = PLACEHOLDER.sub(fill, route.path)
        if any(part in (".", "..") for part in path.split("/")):
            # the HTTP client would resolve it: a call to another address than the route's
            raise _BadPath("an argument makes the path leave its route")
        params = {p: args[a] for p, a in route.query.items() if args.get(a) is not None}
        out = dict(self.upstream_headers[route.upstream])
        for h in up.forward_headers:
            if (v := headers.get(h.lower())) is not None:
                out[h] = v
        if token:
            out[self.config.token_header] = token
        body = dict(args) if route.body == "arguments" else None
        return up.url.rstrip("/") + path, route.method, params, out, body

    async def upstream(
        self,
        route: Route,
        args: Mapping[str, Any],
        headers: Mapping[str, str],
        token: str | None,
        receipt_id: UUID | None = None,
    ) -> httpx.Response:
        url, method, params, out, body = self._request(route, args, headers, token)
        out = {k: v for k, v in out.items() if k.lower() != RECEIPT_ID_HEADER.lower()}
        if receipt_id is not None:
            out[RECEIPT_ID_HEADER] = str(receipt_id)
        up = self.config.upstreams[route.upstream]
        # a connection for each call: on one that was kept open and has died, nobody could say whether a
        # refund arrived
        transport = self.upstream_transport
        async with httpx.AsyncClient(timeout=up.timeout_s, transport=transport, verify=_trusted()) as c:
            # not compressed: a small answer could become a very large one while it is read
            out = {"Accept-Encoding": "identity", **out}
            limit, read = self.config.max_response_bytes, bytearray()
            async with c.stream(method, url, params=params, headers=out, json=body) as r:
                async for chunk in r.aiter_bytes():
                    read += chunk
                    if len(read) > limit:
                        raise TooLarge(r, limit)
            kept = [
                (k, v) for k, v in r.headers.multi_items() if k not in ("content-encoding", "content-length")
            ]
            return httpx.Response(r.status_code, headers=kept, content=bytes(read), request=r.request)

    async def _approval(
        self, spec: ApprovalLookup | None, args: Mapping[str, Any], headers: Mapping[str, str]
    ) -> Any:
        """The approval as the system of record holds it. The agent only names it."""
        if spec is None or not args.get(spec.id_arg):
            return None
        lookup = self.config.tools[spec.tool]
        try:
            r = await self.upstream(lookup, {spec.id_arg: args[spec.id_arg]}, headers, None)
            if r.status_code != 200:
                return None
            a = r.json()
            if not isinstance(a, dict):
                return None
            effective_status("APPROVED", a.get("expires_at"))  # a date that can be read, or none
        except (httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
            log.warning("the approval could not be read: %s", type(exc).__name__)
            return None
        return {
            "id": a.get("id"),
            "status": a.get("state") or str(a.get("status", "")).upper(),
            "binding_digest": a.get("binding_digest"),
            "expires_at": a.get("expires_at"),
        }

    def _source_at(self, keys: list[str], args: Mapping[str, Any]) -> "Spot | None":
        """Where a fact is read that the call does not name by the source's own argument: the source's
        placeholder can be called anything."""
        for source in self.config.facts:
            if (by := _binds(source, keys)) is not None:
                return Spot(source, tuple(keys[: source.count(".") + 1]), {**args, **by})
        return None

    def _whose(self, tool: str, args: Mapping[str, Any]) -> "list[Spot]":
        """The facts that say whose the records are that the call names, for the rules of `objects`."""
        out: dict[Spot, None] = {}
        for b in self.engine.policy.bound(tool):
            for one in b.records(args)[:MOST_RECORDS]:
                keys = place(b.rule.fact, one)
                if keys and (spot := self._source_at(keys, args)):
                    out[spot] = None
        return [*out]

    def _spot_of(self, d: Decision, args: Mapping[str, Any], whose: "list[Spot]") -> "Spot | None":
        """Which source has the fact that a decision is missing."""
        if d.missing is None:
            return None
        if d.missing_by is not None:
            at = tuple(place(d.missing, d.missing_by) or ())
            return next((s for s in whose if s.keys == at[: len(s.keys)]), None)
        source = next((p for p in self.config.facts if _under(p, str(d.missing))), None)
        return Spot(source, tuple(place(source, args) or ()), args) if source else None

    async def _read_fact(
        self,
        spot: "Spot",
        headers: Mapping[str, str],
        session: Session,
        fresh: dict["Spot", Any],
    ) -> dict[str, Any]:
        """Asks the system of record for a fact, as the agent could have. The answer goes to the observer
        and not to the agent. What cannot be read stays unknown, and the policy refuses as before.
        `fresh` gets the value itself, for the one decision it is read for."""
        path, args = spot.source, spot.args
        source = self.config.facts[path]
        wanted = source.args or {name: name for name in PLACEHOLDER.findall(path)}
        given = {param: args.get(arg) for param, arg in wanted.items()}
        out: dict[str, Any] = {
            "tool": source.tool,
            "status": None,
            "result_digest": None,
            "attestation": None,
        }
        try:
            if (route := self.config.tools.get(source.tool)) is not None:
                r = await self.upstream(route, given, headers, None)
                out |= {"status": r.status_code, "result_digest": _digest_of_body(r.content)}
                payload = r.json() if r.is_success else None
            else:
                if None in given.values():
                    return out
                upstream, _ = self.mcp_tools[source.tool]
                if (held := await self._as_pinned(upstream, source.tool, headers)) is not None:
                    log.warning("a fact was not read: %s", held[0].reason)
                    return out
                result = await upstream.call(source.tool, given, {}, headers)
                out |= {"status": 200, "result_digest": _result_digest(result)}
                payload = None if result.is_error else _result_payload(result)
        except (httpx.HTTPError, UpstreamError, KeyError, ValueError) as exc:
            log.warning("a fact could not be read with %s: %s", source.tool, type(exc).__name__)
            return out
        if payload is not None:
            keys = [*spot.keys]
            if source.refresh == "never" or not keys:
                self._observe(source.tool, given, payload, session)
                return out
            # nothing is awaited here, so no other call of the session sees it without the old value
            old = _at(session.facts, keys)
            session.facts = _with(session.facts, keys, _NOTHING)
            self._observe(source.tool, given, payload, session)
            if (new := _at(session.facts, keys)) is not _NOTHING:
                fresh[spot] = copy.deepcopy(new)
            elif old is not _NOTHING:  # not for this decision, but the session may go on with it
                session.facts = _with(session.facts, keys, old)
        return out

    def _changed(
        self,
        rule: ToolPolicy,
        d: Decision,
        args: Mapping[str, Any],
        had: dict[str, Any],
        now: dict[str, Any],
    ) -> list[str]:
        """The tools whose earlier answer the refusal does not fit any more. Only for a rule that compares
        a fact, and only tools the agent may ask itself. Whose order it is now is not told."""
        if d.outcome == "ALLOW":
            return []
        kind, _, arg = (d.rule or "").partition(":")
        compared = {
            "business_constraint": rule.constraints,
            "escalate": rule.escalate_when,
            "approval": [*rule.approval.when, *rule.approval.when_any] if rule.approval else [],
        }.get(kind, [])
        out = set()
        for f in {c.fact for c in compared if c.fact in had and arg in ("", c.about)}:
            new = _at(now, place(f, args) or [])
            if new is not _NOTHING and new != had[f]:
                out |= {s.tool for path, s in self.config.facts.items() if _under(path, f)}
        return sorted(out & set(self.engine.policy.tools))

    async def _took_effect(
        self, tool: str, arguments: Mapping[str, Any], headers: Mapping[str, str], answered: bool | None
    ) -> tuple[bool | None, dict[str, Any] | None]:
        """Whether an earlier call with this idempotency key was carried out, and the lookup that says so.
        `answered`: the tool told this gateway that it was, or (False) that it accepted it. None: nobody can
        tell, which is not a yes."""
        otherwise = answered or None
        entry = self._reconcile_entry(tool, arguments, headers)
        spec = self._spec(tool)
        if entry is None or spec is None or spec.reconcile is None or spec.reconcile.args_from_answer:
            return otherwise, None  # by the number of the work nobody can ask before there is an answer
        # `sent_at` 0: "nothing there" is an answer at once, since the call is then only decided anew
        earlier = {"receipt_id": "(a retry)", "sent_at": 0, "accepted": answered is False}
        found = await self._look_up({**entry, "tool": tool, **earlier})
        if found is None or found[0] == "undecided":
            nothing = {"status": None, "result_digest": None, "attestation": None}
            return otherwise, {"tool": spec.reconcile.tool, **nothing}
        if found[0] == "ruled_out":  # not the work, and something else perhaps: that is no "no"
            return None, found[1]
        return found[0] == "committed", found[1]

    # ------------------------------------------------------------------ receipts

    def _recover(self) -> int:
        """Signs a receipt for each call the intent journal holds without one in the spool: the
        gateway stopped after sending it upstream and before it could sign the answer. The
        receipt says the outcome is unknown; a call whose tool can be reconciled is listed
        first (`Unresolved`), to be looked up in the system of record. Then each session with a
        call in flight is closed (`reason: crashed`): the gateway forgot its sessions, and every
        call it made for them before it stopped is now in the chain. Raises SpoolError if it
        cannot (the gateway does not start: those calls would stay unrecorded)."""
        pending = self.intents.pending()
        if not pending:
            return 0
        have = self.spool.receipt_ids()
        signed = 0
        # (session, trace) -> its context and calls in flight; a call signed before the stop
        # whose intent was not yet removed was in flight too
        crashed: dict[tuple[Any, Any], tuple[dict[str, Any], int]] = {}
        for entry in pending:
            ctx = entry["receipt"].get("context") or {}
            key = (ctx.get("session_id"), ctx.get("trace_id"))
            n = crashed[key][1] if key in crashed else 0
            crashed[key] = ({**ctx, "span_id": None, "tool_call_id": None}, n + 1)
        for entry in pending:
            rid, body = UUID(entry["receipt_id"]), entry["receipt"]
            if str(rid) not in have:
                spec = self._spec(str(body.get("tool")))
                lookup = entry.get("reconcile")
                whose = self.earlier.whose(body)
                if self.unresolved.has(str(rid)):
                    pass  # stopped between listing and signing it: what it says there is more than we know
                elif entry.get("task") and spec is not None:  # it had started, and can be asked for
                    kept = {k: entry[k] for k in ("task", "sent_at", "counted") if entry.get(k)}
                    made = {"tool": body["tool"], "context": body["context"], "accepted": True, **whose}
                    self.unresolved.add(str(rid), {**made, **kept, **(lookup or {})})
                elif (
                    lookup
                    and spec is not None
                    and spec.reconcile is not None
                    and not spec.reconcile.args_from_answer  # it was in the answer
                ):
                    self.unresolved.add(
                        str(rid),
                        {
                            "tool": body["tool"],
                            "context": body["context"],
                            "sent_at": entry.get("sent_at"),
                            "args": lookup["args"],
                            "headers": lookup.get("headers") or {},
                            "asked": lookup.get("asked") or {},
                            **whose,
                            **({"first": lookup["first"]} if lookup.get("first") else {}),
                            **({"counted": entry["counted"]} if entry.get("counted") else {}),
                        },
                    )
                else:
                    self.earlier.keep(str(rid), body, None, entry.get("sent_at"), heard=False)
                said = "outcome unknown: the gateway stopped after sending the call upstream"
                body = {
                    **body,
                    "reason": (f"{body['reason']}; {said}" if body.get("reason") else said)[:1000],
                    "upstream": {
                        "status": None,
                        "latency_ms": None,
                        "result_digest": None,
                        "attestation": None,
                        "unknown": True,
                    },
                }
                envelope = self.chain.call(body, receipt_id=rid)
                self.spool.append(Record("receipt", self.chain.seq, self.chain.prev, envelope))
                signed += 1
                log.warning("signed receipt %s for a call whose outcome is unknown", rid)
        # closed after every call is signed and before an intent is removed: stopping in between
        # signs them again on the next start (a second crashed close says the same)
        for context, calls in crashed.values():
            envelope = self.chain.close(context, calls=calls, last_seq=self.chain.seq, reason="crashed")
            self.spool.append(Record("receipt", self.chain.seq, self.chain.prev, envelope))
            log.warning("closed session %s after the stop", context.get("session_id"))
        for entry in pending:
            self.intents.done(UUID(entry["receipt_id"]))
        return signed

    def _start(self) -> None:
        """Signs a `start` receipt over an existing chain, after recovery: the sessions this
        process starts with are empty, so a session's next close counts only the calls after
        it. A new chain needs none (there was no session to forget)."""
        if self.chain.seq == 0:
            return
        envelope = self.chain.start(recovered=self.recovered)
        self.spool.append(Record("receipt", self.chain.seq, self.chain.prev, envelope))

    def _reconcile_entry(
        self, tool: str, arguments: Mapping[str, Any], headers: Mapping[str, str]
    ) -> dict[str, Any] | None:
        """What a later lookup of this call needs, kept with its intent: the lookup's arguments, the
        headers its upstream gets from the agent's call (never credentials), and what the call asked for, if
        that is what the record is compared with."""
        called = self._spec(tool)
        if called is None or called.reconcile is None:
            return None

        def kept(look: Reconcile | FirstRecord) -> dict[str, Any]:
            if (lookup := self.config.tools.get(look.tool)) is not None:
                forwarded = self.config.upstreams[lookup.upstream].forward_headers
            else:
                forwarded = self.mcp_tools[look.tool][0].server.forward_headers
            return {
                "args": {param: arguments.get(arg) for param, arg in look.args.items()},
                "headers": {h.lower(): headers[h.lower()] for h in forwarded if h.lower() in headers},
                "asked": {a: arguments.get(a) for a in sorted(look.asked)},
            }

        first = called.first_record
        return {
            **kept(called.reconcile),
            **({"first": kept(first)} if isinstance(first, FirstRecord) else {}),
        }

    async def reconcile(self) -> dict[str, int]:
        """Looks up each call of unknown outcome in the system of record, with its tool's
        `reconcile` lookup, and signs a reconcile receipt for each it can decide: `committed`
        when the lookup finds its effect, `not_committed` when it does not and the call was sent
        at least `settle_s` ago. Undecided calls (lookup failed, not settled, not finished) are tried
        again, the older the call the less often: work that takes hours is not asked for every round."""
        out = {"committed": 0, "not_committed": 0, "undecided": 0}
        if self.broken or self.no_signer or self._reconciling.locked():
            return out
        async with self._reconciling:
            await self.earlier.flush()
            entries = await asyncio.to_thread(self.unresolved.all)
            self._looked = {e["receipt_id"]: self._looked.get(e["receipt_id"], 0.0) for e in entries}
            left = iter(entries)

            async def work() -> None:
                for entry in left:  # shared: each of the workers takes the next one
                    looked = await self._reconcile_one(entry) if self._due(entry) else None
                    if looked is None or not looked.signed:
                        out["undecided"] += 1
                    else:
                        out["committed" if looked.found == "committed" else "not_committed"] += 1

            done = await asyncio.gather(*(work() for _ in range(LOOKUPS)), return_exceptions=True)
        for failed in done:
            if isinstance(failed, BaseException) and not isinstance(failed, SpoolError):
                raise failed
        return out

    def _due(self, entry: dict[str, Any]) -> bool:
        """A call is looked up again once a tenth of its age has passed since the last time, at the latest
        after an hour. Not while its agent still waits: before its own receipt is signed what became of it
        would stand in the chain before the call, and then it is looked up there (`_look_now`). The round's
        list can be older than that."""
        call = entry["receipt_id"]
        if call in self._in_call or not self.unresolved.has(call):
            return False
        now = time.time()
        if (settling := entry.get("settling")) is not None:
            return not float(entry.get("sent_at") or 0) <= now < settling["until"]
        if call in self._waiting:  # the list is from before it was decided
            return False
        wait = min(max(now - float(entry.get("sent_at") or 0), 0) / 10, 3600)
        wait = max(wait, float((entry.get("task") or {}).get("every_s", 0)))  # as often as the server wishes
        # a clock that was set back is no reason to wait
        return not 0 <= now - self._looked[entry["receipt_id"]] < wait

    async def _look_now(
        self, entry: dict[str, Any], within: float, done: Outcome, status: int, session: Session, once: str
    ) -> None:
        """The tool answered, and its answer does not show the work: the system of record is read once before
        the agent hears anything, so that it does not have to say "I do not know" when one look would tell.
        `within`: what is left of the time the tool itself had, so no call takes longer than it could before.
        What cannot be signed is not told."""
        if within <= 0:
            return
        try:
            looked = await self._reconcile_one(entry, within)
        except Exception as exc:  # noqa: BLE001 - the call was made: its answer goes out as it is
            log.warning("call %s could not be looked up at once: %s", entry["receipt_id"], type(exc).__name__)
            return
        if looked is None:
            return
        outcome, said = looked.found, bool(entry.get("shown"))
        done.note = self._in_words(entry, looked)
        if outcome in ("undecided", "contested", "unsure"):
            return
        done.open = False
        if done.answer is not None:
            done.answer.status = status if outcome == "committed" else 422
        elif done.result is not None and outcome != "committed":
            done.result = done.result.model_copy(update={"is_error": True})
        if said and looked.first is not None and looked.first.shows is False:
            _take_back(done)
        if once and outcome == "committed":
            session.carried_out[once] = True
        elif once and outcome == "not_committed" and not session.carried_out.get(once):
            session.carried_out.pop(once, None)  # not carried out: it may be tried again

    def _in_words(self, entry: Mapping[str, Any], looked: Looked) -> str:
        """What the agent is told after the record of its call was read."""
        called = self._spec(entry["tool"])
        assert called is not None and called.reconcile is not None  # it was just looked up with it
        look = called.reconcile
        text = say_record(looked.found, look.tool, looked.half_done, looked.first, bool(entry.get("shown")))
        if looked.found == "ruled_out" and look.status and (rule := look.status.failed_if) and rule.message:
            text += f" The reason: {rule.message.rstrip('.')}."
        return text

    async def _tell_later(self, entry: Mapping[str, Any], looked: Looked) -> None:
        """What became of a call is known, and its agent has gone on without it."""
        says = earlier.SAY_WORK[looked.found] if "task" in entry else self._in_words(entry, looked)
        state: earlier.State = "done" if looked.found == "committed" else "not_done"
        await self.earlier.became(entry, state, says)

    async def _reconcile_one(self, entry: dict[str, Any], within: float | None = None) -> Looked | None:
        """Looks one call up and signs what became of it, if that is decided. `within`: seconds for the
        lookup alone, and then TimeoutError. None: it could not be read, or somebody else has done it."""
        call = entry["receipt_id"]
        async with self.earlier.lock(call):
            if call not in self._in_call:  # the entry may be from before somebody else looked
                now = await asyncio.to_thread(self.unresolved.get, call)
                if now is None or ("settling" in now and "settling" not in entry):
                    return None
                entry = now
            return await self._reconcile_now(entry, within)

    async def _reconcile_now(self, entry: dict[str, Any], within: float | None) -> Looked | None:
        call = entry["receipt_id"]
        self._looked[call] = time.time()
        if "settling" in entry:
            return await self._settled(entry)
        began = time.monotonic()
        async with asyncio.timeout(within):
            looked = await self._look_up(entry)
        if looked is None:
            return None
        outcome, lookup, rid = looked
        if outcome == "undecided":
            await self.earlier.became(entry, "open", earlier.still(entry))  # it can wait for its user by now
            return Looked("undecided")
        if outcome == "committed" and (why := await self._contested(call, entry)):
            return Looked(why)
        first = None
        if outcome in _NOT_DONE:
            left = None if within is None else within - (time.monotonic() - began)
            first = await self._read_first(entry, left)
        behind = first if first is not None and first.shows is False and not first.same else None
        if behind and (until := self._settles(entry)) > time.time():
            await self._wait_for_first(entry, outcome, lookup, behind, until)
            await self._tell_later(entry, Looked(outcome, first))
            return Looked(outcome, first)
        half_done = _half_done(outcome, entry, first)
        await self._sign(_reconciled(entry, outcome, lookup, half_done, first), None, rid)
        await self._tell_later(entry, Looked(outcome, first, half_done))
        await asyncio.to_thread(self.unresolved.remove, call)
        # after the entry is gone, or a crash could give it back twice. What may have changed something counts
        if outcome == "not_committed":
            await self._give_back(entry.get("counted"), call)
        await self._over(call, entry, done=outcome == "committed")
        if outcome == "committed":
            await self._again_later(call, entry)
        # one that was looked up at once is a call like any other, and no sign of trouble
        log.log(logging.WARNING if within is None else logging.INFO, "call %s reconciled: %s", call, outcome)
        return Looked(outcome, first, half_done, signed=True)

    # ------------------------------------------------------------------ the first record (ADR-0067)

    def _settles(self, entry: Mapping[str, Any]) -> float:
        """Until when a record can still be behind what the call did to it."""
        spec = self._spec(str(entry.get("tool")))
        assert spec is not None and spec.reconcile is not None  # it was just looked up with it
        return float(entry.get("ended_at") or entry.get("sent_at") or 0) + spec.reconcile.settle_s

    async def _read_first(self, entry: dict[str, Any], within: float | None = None) -> FirstRead | None:
        """Whether the record that the tool itself writes has what the call asked for. `within`: seconds, and
        then it counts as not read. None: the tool has no `first_record`."""
        called = self._spec(str(entry.get("tool")))
        spec = called.first_record if called else None
        if called is None or spec is None:
            return None
        if spec == "same":
            assert called.reconcile is not None  # the config asks for it
            return FirstRead(called.reconcile.tool, shows=False, same=True)
        unread, asked = FirstRead(spec.tool), entry.get("first")
        by = (*spec.args, *spec.args_from_answer)
        if not asked or not all(_names_one(asked["args"].get(p)) for p in by):
            log.warning("cannot read the first record of call %s: nothing to ask by", entry["receipt_id"])
            return unread
        if within is not None and within <= 0:
            return unread
        evidence: dict[str, Any] = {"tool": spec.tool, "status": None, "result_digest": None}
        data: Any = None
        try:
            async with asyncio.timeout(within):
                if (route := self.config.tools.get(spec.tool)) is not None:
                    r = await self.upstream(route, asked["args"], asked["headers"], None)
                    evidence |= {"status": r.status_code, "result_digest": _digest_of_body(r.content)}
                    data = {spec.found: None} if r.status_code == 404 else r.json() if r.is_success else None
                elif (answer := await self._ask_mcp(spec.tool, {**entry, **asked})) is not None:
                    evidence |= {"status": 200, "result_digest": answer[1]}
                    data = answer[0]
        except (httpx.HTTPError, KeyError, ValueError, TimeoutError) as exc:
            why = type(exc).__name__
            log.warning("the first record of call %s was not read: %s", entry["receipt_id"], why)
        shows = _shows_it(spec, data, asked.get("asked") or {})
        if data is not None and shows is None:
            log.warning(
                "%s answered for call %s without %r or %r: it says nothing about the change",
                spec.tool,
                entry["receipt_id"],
                spec.found,
                spec.status.field,
            )
        return FirstRead(spec.tool, shows, {**evidence, "shows": shows})

    async def _wait_for_first(
        self, entry: dict[str, Any], outcome: Found, lookup: dict[str, Any], first: FirstRead, until: float
    ) -> None:
        """The work was not done, and that stays so. But the first record does not show the change yet, and
        can be behind: it is read once more at `until`, and then the receipt is signed. What the decision
        itself brings with it does not wait. On disk before anybody hears of it, also for a restart."""
        call = entry["receipt_id"]
        # an attestation of the lookup is over the id of a receipt that is not signed now
        settling = {
            "until": until,
            "outcome": outcome,
            "lookup": {**lookup, "attestation": None},
            "first": first.evidence,
        }
        await asyncio.to_thread(self.unresolved.add, call, {**entry, "settling": settling})
        self._waiting.add(call)
        if outcome == "not_committed":  # only here: `_settled` gives nothing back, also after a crash
            await self._give_back(entry.get("counted"), call)
        await self._over(call, entry, done=False)

    async def _settled(self, entry: dict[str, Any]) -> Looked:
        """The last look at a call whose first record did not show the change: both records are read again,
        and what they say is signed. The outcome is the one the agent was told."""
        call, before = entry["receipt_id"], entry["settling"]
        outcome: Found = before["outcome"]
        lookup, rid, seen = before["lookup"], uuid4(), before["first"]
        first = await self._read_first(entry)
        now = await self._look_up(entry)
        if now is not None and now[0] == "committed":
            # both can have it by now: the agent tried again, or a person has put it right. That says nothing
            # about this call, so what was read after it is signed
            first = FirstRead(seen["tool"], seen["shows"], seen)
        elif now is not None and now[0] in _NOT_DONE:
            _, lookup, rid = now
        half_done = _half_done(outcome, entry, first)
        await self._sign(_reconciled(entry, outcome, lookup, half_done, first), None, rid)
        if half_done:  # the agent was told that it is not
            await self._tell_later(entry, Looked(outcome, first, half_done))
        await asyncio.to_thread(self.unresolved.remove, call)
        self._waiting.discard(call)
        log.info("call %s reconciled: %s%s", call, outcome, ", half done" if half_done else "")
        return Looked(outcome, first, half_done, signed=True)

    # ------------------------------------------------------------------ does it stay so (ADR-0064)

    def _place(self, entry: Mapping[str, Any]) -> tuple[str, str] | None:
        """Where a call is looked up, and what it wants to be there. The same place for every tool that is
        looked up in the same way; one looked up by its own key is alone there. None: that cannot be said."""
        called = self._spec(str(entry.get("tool")))
        spec = called.reconcile if called else None
        args = entry.get("args") or {}
        if spec is None or spec.status is None:
            return None
        if not all(_names_one(args.get(p)) for p in (*spec.args, *spec.args_from_answer)):
            return None
        asked = entry.get("asked") or {}
        wants = [str(asked.get(m[1])) if (m := PLACEHOLDER.fullmatch(d)) else d for d in spec.status.done]
        named = {k: str(v) for k, v in args.items()}
        return json.dumps([spec.tool, named, spec.status.field], sort_keys=True), json.dumps(sorted(wants))

    def _change(self, call: str, entry: Mapping[str, Any]) -> Change | None:
        place = self._place(entry)
        return Change(call, *place, float(entry.get("sent_at") or 0)) if place is not None else None

    def _on_its_way(
        self, call: str, entry: Mapping[str, Any], waits: float = 0
    ) -> tuple[Change, float] | None:
        """A change that left, and nobody knows yet what became of it. Also one that the tool answered without
        showing the work: it can arrive as late. `waits`: how long the gateway is still waiting for it.
        With it, until when it can still arrive."""
        spec, c = self._spec(str(entry.get("tool"))), self._change(call, entry)
        if c is None or spec is None or spec.reconcile is None:
            return None
        return c, c.sent_at + waits + spec.reconcile.settle_s

    async def _contested(self, call: str, entry: Mapping[str, Any]) -> Literal["contested", "unsure"] | None:
        """Whether what became of another call that asked for something else in the same place is still open.
        What is there now may then not stay, and two calls would be signed as done where one of them is.
        `unsure`: the other copies cannot be asked, and what is not known is not said to be done."""
        if (mine := self._change(call, entry)) is None:
            return None
        try:
            async with asyncio.timeout(COPIES_S):  # the agent may be waiting
                return "contested" if await self.changes.contested(mine) else None
        except (StateUnavailable, TimeoutError):
            log.warning("whether another change is open where call %s made one cannot be read", call)
            return "unsure"

    async def _over(self, call: str, entry: Mapping[str, Any], done: bool) -> None:
        """What became of a call is known. If the copies cannot be told, they count it as open until it could
        no longer arrive."""
        if (mine := self._change(call, entry)) is None:
            return
        try:
            async with asyncio.timeout(COPIES_S):
                if done and (last := self._looked_at_until(entry)) is not None:
                    await self.changes.done(mine, last)
                else:
                    await self.changes.close(mine)
        except (StateUnavailable, TimeoutError):
            log.warning("the other gateways were not told what became of call %s", call)

    def _looked_at_until(self, entry: Mapping[str, Any]) -> float | None:
        """Until when a change that was made before this one, in the same place, may be looked at again. None:
        no tool with this lookup is looked at a second time."""
        called = self._spec(str(entry.get("tool")))
        assert called is not None and called.reconcile is not None  # it has a place
        record = called.reconcile.tool
        waits = [k.look_again_s for k in self.config.looked_up if k.tool == record and k.look_again_s]
        return time.time() + max(waits) + LOOKED_AT_LATE_S if waits else None

    async def _again_later(self, call: str, entry: dict[str, Any]) -> None:
        """A call that is done: what was asked for before in the same place need not be there any longer, and
        this one is looked up once more if its tool wants that."""
        spec, place = self._spec(str(entry.get("tool"))), self._place(entry)
        if place is None or spec is None or spec.reconcile is None:
            return
        sent = float(entry.get("sent_at") or 0)
        if spec.reconcile.look_again_s is None:
            await asyncio.to_thread(self.again.settled, place[0], sent)
            return
        kept = {k: entry.get(k) for k in ("tool", "context", "args", "headers", "asked")}
        due = time.time() + spec.reconcile.look_again_s
        add = {**kept, "receipt_id": call, "sent_at": sent, "place": place[0], "due": due}
        try:
            await asyncio.to_thread(self.again.add, add)
        except SpoolError as exc:  # the call is done and signed: what is lost is the second look
            log.error("call %s is not looked at again: %s", call, exc)

    async def look_again(self) -> int:
        """Reads the record once more for each call whose second look is due. One that no longer shows the
        work is signed (`no_longer`), and a person hears of it. Returns how many those were."""
        if self.broken or self.no_signer or self._looking_again.locked():
            return 0
        async with self._looking_again:
            left = iter(self.again.due(time.time()))
            gone = 0

            async def work() -> None:
                nonlocal gone
                for entry in left:  # shared: each of the workers takes the next one
                    gone += await self._second_look(entry)

            done = await asyncio.gather(*(work() for _ in range(LOOKUPS)), return_exceptions=True)
        for failed in done:
            if isinstance(failed, BaseException) and not isinstance(failed, SpoolError):
                raise failed
        return gone

    async def _second_look(self, entry: dict[str, Any]) -> bool:
        call = entry["receipt_id"]
        if self._place(entry) is None:  # another configuration than the one it was made with
            await asyncio.to_thread(self.again.remove, call)
            return False
        looked = await self._look_up(entry)
        if call not in self.again.held:  # a later change of the same place was done meanwhile
            return False
        newer: Literal["open", "done"] | None = None
        if looked is not None and looked[0] != "committed":
            try:  # asked after the record was read: what has changed it by then was told before it left
                newer = await self.changes.later(Change(call, entry["place"], "", entry["sent_at"]))
            except StateUnavailable:
                looked = None
        if looked is None or newer == "open":
            # it could not be read, or what became of a later change will say why it is different
            now = time.time()
            wanted = entry.setdefault("wanted", entry["due"])
            entry["due"] = now + max(AGAIN_RETRY_S, now - wanted)  # each wait as long as all before it
            return False
        gone = looked[0] != "committed" and newer != "done"  # else somebody wanted it so
        if gone:
            body = {
                "kind": "reconcile",
                "context": entry["context"],
                "tool": entry["tool"],
                "reconciles": call,
                "outcome": "no_longer",
                "lookup": looked[1],
            }
            await self._sign(body, None, looked[2])
            log.warning("call %s was done, and the system of record no longer shows it", call)
        await asyncio.to_thread(self.again.remove, call)
        return gone

    async def _look_up(self, entry: dict[str, Any]) -> tuple[Found, dict[str, Any], UUID] | None:
        """What the system of record says of a call, and the lookup for its receipt. None: it did not say
        anything that can be read, which is not the same as `undecided`."""
        if "task" in entry:
            ended = await self._ended(entry)
            if ended is not None or "task" in entry:
                return ended
        called = self._spec(str(entry.get("tool")))
        spec = called.reconcile if called else None
        if spec is None:
            log.warning("cannot reconcile call %s: its tool has no reconcile lookup", entry["receipt_id"])
            return None
        if not _can_be_asked(spec, entry["args"]):
            # a route leaves such a query out, and would then find what others did
            log.warning("cannot reconcile call %s: it had no value to look it up by", entry["receipt_id"])
            return None
        rid, whole = uuid4(), True  # the reconcile receipt's id: an attesting upstream signs over it
        lookup: dict[str, Any]
        if spec.tool not in self.config.tools:
            answer = await self._ask_mcp(spec.tool, entry)
            if answer is None:
                return None
            data, digest = answer
            lookup = {"tool": spec.tool, "status": 200, "result_digest": digest, "attestation": None}
            found = self._found(spec, data, entry)
            return found and (found, lookup, rid)
        try:
            r = await self.upstream(self.config.tools[spec.tool], entry["args"], entry["headers"], None, rid)
        except TooLarge as exc:  # a status page can end in the result itself, which may be a large file
            if spec.status_code is None:
                log.warning("reconcile lookup for call %s failed: %s", entry["receipt_id"], exc)
                return None
            r = httpx.Response(exc.response.status_code, headers=exc.response.headers)
            whole = False
        except (httpx.HTTPError, KeyError) as exc:
            log.warning("reconcile lookup for call %s failed: %s", entry["receipt_id"], type(exc).__name__)
            return None
        lookup = {
            "tool": spec.tool,
            "status": r.status_code,
            "result_digest": _digest_of_body(r.content) if whole else None,
            "attestation": _attestation(r.headers.get(ATTESTATION_HEADER)),
        }
        if r.status_code == 404:
            found = self._found(spec, {spec.found: None}, entry)
        elif (codes := spec.status_code) is not None:
            if r.status_code in codes.done:
                found = "committed"
            elif r.status_code in codes.failed:
                found = "not_committed"
            else:  # an error says something about the question, and nothing about the work
                log.info("call %s is not decided yet: HTTP %s", entry["receipt_id"], r.status_code)
                found = None if r.is_error else "undecided"
        elif r.is_success:
            try:
                data = r.json()
            except ValueError:
                return None
            found = self._found(spec, data, entry)
        else:
            return None
        return found and (found, lookup, rid)

    # ------------------------------------------------------------------ work that takes long (ADR-0069)

    async def _wait_for(
        self,
        upstream: McpUpstream,
        task: dict[str, Any],
        headers: Mapping[str, str],
        until: float,
        over: bool,
    ) -> TaskNow | None:
        """Asks for work that the server has started, as often as it wishes, `until` the tool's time is up.
        `over`: it said at once that the work has ended. None: it has not by then. A look that fails says
        nothing about the work."""
        now, wait = None, 0 if over else task["every_s"]
        while now is None or not (now.over or now.status in ("input_required", "gone")):
            if time.monotonic() + wait >= until:
                return None
            await asyncio.sleep(wait)
            try:
                async with asyncio.timeout(until - time.monotonic()):
                    now = await upstream.task(task["id"], headers)
                task["every_s"] = now.every_s
            except (UpstreamError, TimeoutError) as exc:
                log.warning("work of %s was not asked for: %s", upstream.name, type(exc).__name__)
            wait = task["every_s"]
        return now

    async def _ended(self, entry: dict[str, Any]) -> tuple[Found, dict[str, Any], UUID] | None:
        """What became of work that a server has started. Its result is read like the answer to a call that
        ended at once. If that leaves it to the record, there is no `task` in the entry any more. None with
        one: nothing is known yet."""
        call, tool, task = entry["receipt_id"], entry["tool"], entry["task"]
        spec = self._spec(tool)
        if tool not in self.mcp_tools or spec is None:
            log.warning("cannot ask for the work of call %s: %s is not configured any more", call, tool)
            return None
        try:
            now = await self.mcp_tools[tool][0].task(task["id"], task["headers"])
        except UpstreamError as exc:
            log.warning("the work of call %s was not asked for: %s", call, exc.message)
            return None
        task |= {"every_s": now.every_s, "status": now.status}
        lookup = {"tool": tool, "status": 200, "result_digest": None, "attestation": None}
        done = None
        if now.result is not None:
            lookup["result_digest"] = _result_digest(now.result)
            done = Outcome(result=now.result)
        if now.over and (now.result is None or now.result.is_error):
            return "ruled_out", lookup, uuid4()  # it had begun, so it may have changed something
        if not now.over and now.status != "gone":
            return "undecided", lookup, uuid4()
        # the work began after the user's no, and its good end can be that of a yes or of a no
        unclear = bool(task.get("said_no")) and _any_answer_is_a_yes(spec)
        if done is not None and not unclear:
            says = self._says(tool, spec, done, 200, task["asked"])
            if says != "open":
                return "committed" if says == "done" else "not_committed", lookup, uuid4()
        rest, look = None, spec.reconcile
        if look is not None and (look.follows or unclear) and "args" in entry:
            rest = self._with_the_answers(tool, entry, done)
        if rest is not None and unclear:
            # the tool has not said that it would do it. So that the record does not have it is an answer,
            # and it has its time for that from the end of the work
            rest = {k: v for k, v in rest.items() if k != "accepted"} | {"ended_at": time.time()}
            rest = rest if _can_be_asked(look, rest["args"]) else None
        if rest is None:
            log.warning("nobody can say what became of call %s: a person has to look", call)
            says_so = SAY_DECLINED if unclear and done is not None else earlier.SAY_NOBODY
            await self.earlier.became(entry, "unknown", says_so)
            await asyncio.to_thread(self.unresolved.remove, call)
            return None
        if done is not None and self._shows(spec, done, {"status": 200}, task["asked"]):
            rest["shown"] = True
        entry.clear()
        entry.update({k: v for k, v in rest.items() if k != "task"})
        await asyncio.to_thread(self.unresolved.add, call, entry)  # the server may forget the work now
        return None

    def _found(self, spec: Reconcile, data: Any, entry: dict[str, Any]) -> Found | None:
        """Whether the call took effect, by the lookup's answer. None: it is not the answer to that."""
        if not isinstance(data, dict) or spec.found not in data:
            # not the answer the lookup promises (an error body, another schema): an absent
            # field is not an empty one, so it decides nothing
            log.warning("reconcile lookup for call %s answered without %r", entry["receipt_id"], spec.found)
            return None
        if not data[spec.found]:
            if entry.get("accepted"):  # the tool took it: that there is no trace of it is for a person
                return "undecided"
            # not there yet, perhaps: the upstream may still be working on it
            return "not_committed" if time.time() >= self._settles(entry) else "undecided"
        if spec.status is None:
            # an accepted call is there from the start. The configuration had a `status` when it was made
            return "undecided" if entry.get("accepted") else "committed"
        says = [_says_of(e, spec.status, entry.get("asked") or {}) for e in _entries(data, spec.status)]
        # a lookup by the call's key gives this call's work, and one entry that did it is enough. A record
        # that decides is a state, like an answer: two parcels are done when both are
        if (all if spec.decides else any)(s == "done" for s in says) and says:
            return "committed"
        if says and all(s in ("failed", "ruled_out") for s in says):
            return "ruled_out" if "ruled_out" in says else "not_committed"
        log.info("call %s is not decided yet: by its %s", entry["receipt_id"], spec.status.field)
        return "undecided"

    async def _ask_mcp(self, tool: str, entry: dict[str, Any]) -> tuple[Any, str | None] | None:
        """A lookup's answer and its digest. One that reports an error has not said that there is nothing."""
        upstream, _ = self.mcp_tools[tool]
        if (held := await self._as_pinned(upstream, tool, entry["headers"])) is not None:
            log.warning("reconcile lookup for call %s not made: %s", entry["receipt_id"], held[0].reason)
            return None
        try:
            result = await upstream.call(tool, entry["args"], {}, entry["headers"])
        except UpstreamError as exc:
            log.warning("reconcile lookup for call %s failed: %s", entry["receipt_id"], exc.message)
            return None
        return None if result.is_error else (_result_payload(result), _result_digest(result))

    async def _sign(
        self, body: dict[str, Any], session: Session | None = None, receipt_id: UUID | None = None
    ) -> str:
        """Signs and spools one receipt, flushed to disk before it returns. Raises SpoolError
        (and stops the gateway) if it cannot, and NoSignature if only the key's service is away: a call
        then waits in `unsigned`, but for one that is written already and could not be flushed. The flush is
        shared with the calls signed around it and runs off the event loop."""
        async with self.lock:
            if self.broken:
                self._wait(body, session, receipt_id, NOT_WRITTEN)
                raise SpoolError(self.broken)
            if self.unsigned:  # those come first, or a close would not count them
                self._wait(body, session, receipt_id)
                raise NoSignature(str(self.no_signer))
            saved = (self.chain.seq, self.chain.prev)
            rid = receipt_id or uuid4()
            sign: Callable[[], dict[str, Any]]
            if body.get("kind") == "close":
                sign = partial(
                    self.chain.close,
                    body["context"],
                    calls=body["calls"],
                    last_seq=body.get("last_seq"),
                    receipt_id=rid,
                )
            elif body.get("kind") == "reconcile":
                sign = partial(
                    self.chain.reconcile, {k: v for k, v in body.items() if k != "kind"}, receipt_id=rid
                )
            else:
                sign = partial(self.chain.call, body, receipt_id=rid)
            try:
                envelope = await self._signature(sign)
            except SignerUnavailable as exc:
                # the call may have been made: its intent is on disk, so a stop now loses nothing either
                self.no_signer = str(exc)
                log.error("no signature, refusing calls until there is one: %s", exc)
                self._wait(body, session, rid)
                raise NoSignature(str(exc)) from exc
            try:
                offset = self.spool.write(Record("receipt", self.chain.seq, self.chain.prev, envelope))
            except SpoolError as exc:
                self.chain.seq, self.chain.prev = saved
                self._stop(exc)
                self._wait(body, session, rid, NOT_WRITTEN)
                raise
            if session is not None:
                session.calls += 1
                session.last_seq = self.chain.seq
        try:
            await self.spool.flushed(offset)
        except SpoolError as exc:
            self._stop(exc)
            raise
        return str(rid)

    def _wait(
        self,
        body: dict[str, Any],
        session: Session | None,
        receipt_id: UUID | None,
        why: str = "there was no signature before",
    ) -> None:
        """Only a call: a close is asked for again, and a reconciliation is looked up again."""
        if session is not None and receipt_id is not None:
            self.unsigned.append(Unsigned(body, session, receipt_id, time.time(), why))

    async def _sign_waiting(self) -> bool:
        """Signs the calls that had to wait, in their order; under the lock. False: not all of them."""
        while self.unsigned:
            w = self.unsigned[0]
            late = f"signed {time.time() - w.since:.0f} s after the call: {w.why}"
            reason = f"{w.body['reason'][: 999 - len(late) - 2]}; {late}" if w.body["reason"] else late
            head = (self.chain.seq, self.chain.prev)
            if (entry := self.unlisted.get(str(w.receipt_id))) is not None:  # before its receipt, as always
                try:
                    await asyncio.to_thread(self.unresolved.add, str(w.receipt_id), entry)
                except SpoolError as exc:
                    self._stop(exc)
                    return False
                del self.unlisted[str(w.receipt_id)]
            try:
                envelope = await self._signature(
                    partial(self.chain.call, {**w.body, "reason": reason}, receipt_id=w.receipt_id)
                )
            except SignerUnavailable as exc:
                self.no_signer = str(exc)
                return False
            try:
                offset = self.spool.write(Record("receipt", self.chain.seq, self.chain.prev, envelope))
            except SpoolError as exc:
                self.chain.seq, self.chain.prev = head
                self._stop(exc)
                return False
            self.unsigned.popleft()
            w.session.calls += 1
            w.session.last_seq = self.chain.seq
            try:
                await self.spool.flushed(offset)
            except SpoolError as exc:
                self._stop(exc)
                return False
            self.intents.done(w.receipt_id)
            log.warning("signed receipt %s late", w.receipt_id)
        return True

    async def _signature(self, sign: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """Adds one envelope to the chain; under the lock. A key that is elsewhere is asked in a thread, so
        that the other calls go on. Raises SignerUnavailable, with the chain as it was."""
        if isinstance(self.chain.key, Ed25519PrivateKey):
            return sign()
        head = (self.chain.seq, self.chain.prev)
        asked = asyncio.ensure_future(asyncio.to_thread(sign))
        try:
            return await asyncio.shield(asked)
        except asyncio.CancelledError:
            # the thread goes on and would move the chain after the lock is gone
            with contextlib.suppress(Exception):
                await asked
            self.chain.seq, self.chain.prev = head
            raise

    def _stop(self, exc: SpoolError) -> None:
        if not self.broken:
            self.broken = str(exc)
            log.error("what a call needs on disk cannot be written, refusing all calls: %s", exc)

    @property
    def needs_restart(self) -> bool:
        """A flush failed: nobody knows what is on the disk, and only a start reads it again. Everything else
        that stops the gateway can pass."""
        return self.spool.failed is not None

    async def write_again(self) -> None:
        """Takes calls again once there is room on the disk, or files can be opened again. Nothing was lost
        meanwhile: what could not be written was refused, or waits in `unsigned`."""
        if self.broken and not self.needs_restart:
            await self.checkpoint()

    async def _can_write(self) -> bool:
        """Not only the spool: the gateway would take one call, and stop again at what that one needs."""
        try:
            for folder in (self.intents.dir, self.unresolved.dir, self.remembered.dir):
                await asyncio.to_thread(can_write, folder)
        except OSError as exc:
            log.info("the disk still cannot be written: %s", exc)
            return False
        return True

    async def checkpoint(self, boundary: dict[str, Any] | None = None) -> bool:
        """Whether one was signed and is on disk."""
        place = await self.store.place()  # before the lock: a database can take a while to say nothing
        totals = await self._totals_now()
        async with self.lock:
            if self.needs_restart or self.broken and not await self._can_write():
                return False
            if not await self._sign_waiting():
                return False
            changed, stopped = self.changed_tools(), self._stop_held()
            try:
                envelope = await self._signature(
                    partial(
                        self.chain.checkpoint,
                        tools_changed=changed,
                        sessions_in=place,
                        boundary=boundary,
                        stopped=stopped,
                        totals=totals,
                        work_not_shown=self.work_not_shown,
                        no_rule=self.no_rule(),
                        nobody_asks=self.nobody_asks(),
                    )
                )
            except SignerUnavailable as exc:
                # nothing is lost yet: calls wait for a checkpoint that can be signed (app.py asks again soon)
                self.no_signer = str(exc)
                log.error("no signature, refusing calls until there is one: %s", exc)
                return False
            self.no_signer = None
            try:
                offset = self.spool.write(Record("checkpoint", self.chain.seq, self.chain.prev, envelope))
            except SpoolError as exc:
                self._stop(exc)
                return False
            self.told, self.told_stop = changed, stopped
        try:
            await self.spool.flushed(offset)
        except SpoolError as exc:
            self._stop(exc)
            return False
        # a call that was under way can have joined those that wait; then it is the next round's
        if self.broken and not self.unsigned and not self.unlisted:
            log.warning("the disk can be written again, and calls are taken again. Before: %s", self.broken)
            self.broken = None
        return True

    async def ask_signer_again(self) -> None:
        if self.no_signer:
            await self.checkpoint()

    # ------------------------------------------------------------------ pinned definitions (ADR-0039)

    def changed_tools(self) -> dict[str, list[str]]:
        return {t: parts for u in self.mcp.values() for t, parts in sorted(u.changed.items())}

    async def watch_tools(self) -> None:
        """Lists the tools of each server with pins, whether or not an agent asks, and tells the platform
        in a checkpoint when one has changed or is again as pinned."""
        for upstream in self.mcp.values():
            if upstream.pins is not None:
                try:
                    await upstream.tools({})
                except UpstreamError as exc:
                    log.warning("MCP server %s: definitions not checked: %s", upstream.name, exc.message)
        if (changed := self.changed_tools()) != self.told:
            for tool, parts in changed.items():
                log.error("tool %s is not as pinned (%s): refused until it is read", tool, ", ".join(parts))
            await self.checkpoint()

    async def _as_pinned(
        self, upstream: McpUpstream, tool: str, headers: Mapping[str, str]
    ) -> tuple[Decision, tuple[int, str, str] | None] | None:
        """A refusal, if the server describes the tool otherwise than a person has read it. If it does not
        answer, nobody can tell: the call does not go out, and the agent hears of the outage."""
        if upstream.pins is None:
            return None
        rule, error = "tool_changed", None
        try:
            await upstream.tools(headers)
        except UpstreamError as exc:
            rule, (status, code, _) = "tool_unchecked", _UPSTREAM_ERRORS[exc.kind]
            error = (status, code, exc.message)
            why = f"cannot tell whether the tool is still as pinned: {exc.message}"
        else:
            if (parts := upstream.changed.get(tool)) is None:
                return None
            why = f"the server no longer describes the tool as pinned ({', '.join(parts)})"
        return Decision("tool", "BLOCK", rule=rule, reason=why[:900], target=tool), error

    # ------------------------------------------------------------------ the agent is stopped (ADR-0056)

    def _stop_held(self) -> dict[str, Any] | None:
        if self.stop.now is None:
            return None
        return {
            "stop_id": str(self.stop.now.id),
            "under_way": len(self.under_way),
            "open": self.unresolved.count(),
        }

    async def ask_stop(self) -> None:
        if self.config.platform is None:
            return
        async with httpx.AsyncClient(
            base_url=self.config.platform.url,
            timeout=ANSWER_S,
            transport=self.platform_transport,
            verify=_trusted(),
        ) as c:
            await self.stop.ask(c, str(self.platform_key))

    async def watch_stop(self) -> None:
        """Asks, and says in a checkpoint when something changed: the stop, or what is left of the calls
        that had gone out before it."""
        await self.ask_stop()
        if self._stop_held() != self.told_stop:
            await self.checkpoint()

    # ------------------------------------------------------------------ a tool call

    async def call(self, tool: str, arguments: dict[str, Any], headers: Mapping[str, str]) -> Answer:
        """A call over HTTP (`POST /tools/{tool}`)."""
        return (await self.invoke(tool, arguments, headers)).http()

    async def invoke(
        self,
        tool: str,
        arguments: dict[str, Any],
        headers: Mapping[str, str],
        meta: Mapping[str, Any] | None = None,
        offer: Offer | None = None,
    ) -> Outcome:
        """One call, from the agent's headers (and an MCP call's `_meta`) to a signed receipt. `offer`: what
        the agent's client can take beside a result, and its answer to an earlier question."""
        began, server = time.monotonic(), self._server(tool)
        if (why := self.room.full(server)) is not None:
            out = Outcome(error=(503, "too_many_calls", why))
        else:
            with self.room.taken(server):
                out = await self._invoke(tool, arguments, headers, meta, offer)
        known = server != OWN or tool == earlier.TOOL
        self.metrics.called(tool if known else OTHER, out, time.monotonic() - began)
        return out

    async def _invoke(
        self,
        tool: str,
        arguments: dict[str, Any],
        headers: Mapping[str, str],
        meta: Mapping[str, Any] | None,
        offer: Offer | None,
    ) -> Outcome:
        offer = offer or Offer()
        headers = {k.lower(): v for k, v in headers.items()}
        path = f"/tools/{tool}" if meta is None else "/mcp"
        meta = meta or {}
        cred = self._credential(headers)
        if cred is None:
            return Outcome(error=(401, "unauthenticated", "unknown agent credential"))
        if self.broken:
            return Outcome(error=(503, "gateway_stopped", STOPPED))
        if self.no_signer:
            return Outcome(error=(503, "signer_unavailable", NO_SIGNER))
        sid = _text(meta.get(META_SESSION)) or headers.get("x-session-id")
        if not sid:
            return Outcome(error=(400, "session_required", "send X-Session-Id"))
        secret_args = self._secret_args(tool)
        try:
            rc.args_digest({k: v for k, v in arguments.items() if k not in secret_args})
        except rc.ReceiptError as exc:  # NaN, a broken character: nothing a receipt could state
            return Outcome(error=(400, "invalid_arguments", str(exc)))
        try:
            session = self._session(cred, sid)
        except StateUnavailable as exc:
            return Outcome(error=(503, "sessions_unavailable", str(exc)))
        route = self.config.tools.get(tool)
        mcp = self.mcp_tools.get(tool)
        spec: Route | McpTool | None = route or (mcp[1] if mcp else None)
        own = tool == earlier.TOOL and self.earlier.offered  # the gateway answers it itself
        reachable = spec is not None or own
        approval = None
        subject: Subject | None = None
        refusal: SubjectRefused | None = None
        asked: ExecutionContext | None = None  # what the call was decided with
        seen: list[str] = []  # what the session had seen before it
        # kept: its user is not looked at, so it is not decided anew if the agent goes on meanwhile
        halted = self.stop.now is not None
        repinned = None
        if not halted:
            try:
                subject = await self._subject(cred, headers, meta, path)
            except SubjectRefused as exc:
                refusal = exc
            repinned = await self._as_pinned(mcp[0], tool, headers) if mcp else None

        rule_of = self.engine.policy.tools.get(tool)
        # where the facts are that this call may not take from the session as they are
        spots = [
            Spot(p, tuple(keys), arguments)
            for p in self.config.facts
            if rule_of is not None and (keys := place(p, arguments)) is not None
        ]
        # and those that say whose the records are that the call names
        whose = self._whose(tool, arguments) if rule_of is not None else []
        anew = [
            s
            for s in dict.fromkeys([*spots, *whose])
            if self.config.facts[s.source].refresh == "before_change"
            and rule_of is not None
            and rule_of.acts()
        ]
        fresh: dict[Spot, Any] = {}  # those of them that were read for this call
        had = {  # what the session knew when the call came
            f: old
            for f in (rule_of.facts(arguments) if rule_of and anew else ())
            if (keys := place(f, arguments)) and (old := _at(session.facts, keys)) is not _NOTHING
        }
        retried = False  # it was carried out before: what it was decided with then still counts
        once = (
            f"{tool}:{arguments.get(rule_of.idempotency.key_arg)}" if rule_of and rule_of.idempotency else ""
        )

        def facts_now() -> dict[str, Any]:
            """The session's facts for this one decision. The session keeps its own."""
            out = session.facts
            for s in anew:
                if s in fresh or not retried:
                    out = _with(out, [*s.keys], fresh.get(s, _NOTHING))
            return out

        rid = uuid4()  # chosen now: what is counted, the upstream and the intent all name the call by it
        replies = offer.responses is not None or offer.state is not None
        about, _, state = (offer.state or "").partition(".")  # the call that asked, and the tool's state
        offer = replace(offer, state=state if "." in (offer.state or "") else None)
        first = True  # the session has not made this call before
        belongs = False  # the answer, to an open question of this very call
        done_so_far: dict[str, Decimal] | None = None  # by the policy's totals, once they were read
        counted: Taken | None = None

        async def count(
            turn: Turn,
            adds: dict[str, Decimal],
            where: dict[str, tuple[str, str]],
            found: tuple[float, dict[str, Ledger | None]] | None,
        ) -> None:
            nonlocal counted
            if adds and found is not None:
                counted = await self._count(turn, cred, session, once, adds, found, where, str(rid))
            elif once:
                counted = self._tried_again(cred, session, once, str(rid))

        async def decide() -> Decision:
            nonlocal done_so_far, first
            async with self._turn(cred, session) as turn:
                done_so_far, found = None, None
                first = not self.engine.is_retry(tool, arguments, session.guard)
                where: dict[str, tuple[str, str]] = {}
                d = judge()
                if d.wants_totals and reachable and asked is not None:
                    # only now: they are held until the turn ends, and other sessions wait for them
                    where = self._where(tool, asked.principal)
                    found = await turn.totals(dict(where.values()))
                    now, ledgers = found
                    done_so_far = {n: v.used(now) for n, (k, _) in where.items() if (v := ledgers[k])}
                    d = judge()
                if d.outcome == "ALLOW" and reachable:
                    await count(turn, d.adds, where, found)
                    if replies and not once:  # one yes is for one call. With a key it is the same call
                        session.guard.asked.pop(about, None)
                    await self._keep(turn, session, tool)
                    if fresh and once:
                        session.decided_with[once] = dict(fresh)
            return d

        def its_question() -> bool:
            whose = session.guard.asked.get(about) if replies else None
            return whose is not None and whose == _question_of(tool, arguments, offer.state)

        def held() -> Decision:
            return Decision("tool", "BLOCK", rule=AGENT_STOPPED, reason=SAY_STOPPED, target=tool)

        def judge() -> Decision:
            nonlocal asked, seen, belongs
            seen = sorted(session.guard.taint)
            belongs = its_question()
            if self.stop.now is not None:
                return held()
            try:
                if refusal is not None:
                    raise refusal
                # each time: another call of the session may have answered while this one waited
                self._same_user(session, subject)
            except SubjectRefused as exc:
                return Decision("tool", "BLOCK", rule=exc.code, reason=str(exc), target=tool)
            if repinned is not None:
                return repinned[0]
            if replies and not belongs:
                return Decision("tool", "BLOCK", rule="question", reason=NO_QUESTION, target=tool)
            asked = replace(
                _asks_as(session, subject, facts_now()),
                approval=approval,
                totals=done_so_far,
                answers=replies,
            )
            return self.engine.check_tool(tool, arguments, asked, session.guard if session.known else None)

        has_rule = self.engine.policy.session_risk is not None
        enforce = self.config.mode == "enforce"
        read: dict[Spot | None, dict[str, Any]] = {}  # each asked for once
        before: bool | None = False  # whether an earlier try of this very call was carried out
        checked = False
        try:
            if halted:
                decision, belongs = held(), its_question()
            else:
                await self._seen_by_others(cred, session, subject)
                decision = await decide()
            while spec and decision.missing:
                spot = self._spot_of(decision, arguments, whose)
                if spot is None or spot in read:
                    break
                if spot in anew and not checked and self.engine.is_retry(tool, arguments, session.guard):
                    checked = True
                    answered = session.carried_out.get(once)
                    before, looked = await self._took_effect(tool, arguments, headers, answered)
                    if looked is not None:
                        read[None] = looked  # not a fact, and listed like one
                    if before:
                        retried = True
                        fresh |= session.decided_with.get(once, {})
                        decision = await decide()
                        continue
                # the others that this call will need are read at the same time, not one after the other
                needed = [spot]
                if spot in anew and rule_of is not None and not retried:
                    needs = rule_of.facts(arguments)
                    needed += [s for s in anew if s in whose or any(_under(s.source, f) for f in needs)]
                elif spot in whose:
                    needed += [s for s in whose if _at(session.facts, [*s.keys]) is _NOTHING]
                needed = [s for s in dict.fromkeys(needed) if s not in read]
                for some in itertools.batched(needed, READ_AT_ONCE):
                    answers = (self._read_fact(s, headers, session, fresh) for s in some)
                    read |= zip(some, await asyncio.gather(*answers), strict=True)
                decision = await decide()
            if spec and decision.outcome == "REQUIRE_APPROVAL":
                # looked up only for a call that is allowed but for its approval
                approval = await self._approval(spec.approval, arguments, headers)
                if approval is not None:
                    decision = await decide()
            let_out = not enforce and reachable and decision.rule != AGENT_STOPPED
            if let_out and decision.outcome != "ALLOW":  # log_only lets it out
                async with self._turn(cred, session) as turn:
                    adds: dict[str, Decimal] = {}
                    where: dict[str, tuple[str, str]] = {}
                    found = None
                    if rule_of is not None and not self.engine.counted_before(tool, arguments, session.guard):
                        who = asked.principal if asked else {}
                        where = self._where(tool, who)
                        adds = {
                            n: v for n, v in self.engine.adds(tool, arguments).items() if v and n in where
                        }
                        found = await turn.totals(dict(where.values())) if adds else None
                    await count(turn, adds, where, found)
                    await self._keep(turn, session, tool)
        except SessionBusy as exc:
            log.error("a call was not made: %s", exc)
            return Outcome(error=(503, "session_busy", str(exc)))
        except StateUnavailable as exc:
            return Outcome(error=(503, "sessions_unavailable", str(exc)))
        except SpoolError as exc:
            self._stop(exc)
            await self._give_back(counted.entry() if counted else None, str(rid))
            return Outcome(error=(503, "gateway_stopped", STOPPED))
        compares = (decision.rule or "").partition(":")[0] in ("business_constraint", "escalate", "approval")
        refused_now = decision.outcome != "ALLOW"
        again = spec and compares and refused_now and not checked
        if again and self.engine.is_retry(tool, arguments, session.guard):
            # facts of now do not fit a call that has changed them itself
            before, looked = await self._took_effect(tool, arguments, headers, session.carried_out.get(once))
            if looked is not None:
                read[None] = looked
        done_before = bool(before) and refused_now
        changed = self._changed(rule_of, decision, arguments, had, facts_now()) if rule_of else []
        if changed and not done_before:
            # the agent goes by what it saw, and would only hear that it may not
            decision.reason += (
                f"; what {' and '.join(changed)} returned earlier in this session has changed since: "
                "look again before you answer"
            )
        if before is None and decision.outcome != "ALLOW":
            # or the agent would tell its user that nothing was done
            decision.reason += "; an earlier call with this idempotency key may have been carried out"
        outcome, rule, reason = decision.outcome, decision.rule, decision.reason
        if done_before:  # no approval is asked for: there is nothing left to approve
            outcome, rule, reason = "BLOCK", "already_done", ALREADY_DONE
            decision.approval_request = None
        if not reachable and outcome == "ALLOW":
            outcome, rule, reason = "BLOCK", "no_route", f"no upstream route for {tool!r}"
        if (rule or "").startswith("total:"):
            self.over[str(rule).partition(":")[2]].add(time.time(), Decimal(1))
        context = self._context(headers, session, meta)
        receipt: dict[str, Any] = {
            "mode": self.config.mode,
            "act": self._act(cred),
            "sub": self._sub(headers, session, meta, subject),
            "context": context,
            "tool": tool,
            "args_digest": rc.args_digest({k: v for k, v in arguments.items() if k not in secret_args}),
            "args_preview": _preview(arguments, secret_args),
            "policy_digest": self.policy_digest,
            "decision": outcome,
            "reason": (f"{rule}: {reason}" if rule else reason)[:1000],
            "approval_id": approval.get("id") if approval and outcome == "ALLOW" else None,
            "token_nonce": None,
            "upstream": {"status": None, "latency_ms": None, "result_digest": None, "attestation": None},
            "enforced": own or bool(spec and spec.enforced),
        }
        if read:  # left out otherwise, as below
            receipt["facts_read"] = list(read.values())
        if has_rule:  # left out otherwise: a platform from before stage 4 refuses it
            receipt["session_taint"] = seen
        said_no = False
        if belongs:  # said of a refused one too: the two are one call to the agent
            receipt["answers"] = about
            said_no = offer.said_no
            if offer.actions:
                said = f"the agent's client says of the tool's question: {_and(offer.actions)}"
                receipt["reason"] = "; ".join(filter(None, [receipt["reason"], said]))[:1000]
        # a stop is no rule of the policy, which log_only only takes notes of
        refused = outcome != "ALLOW" and (enforce or not reachable or rule == AGENT_STOPPED)
        entry: dict[str, Any] | None = None  # the call, if what became of it is to be looked up
        adds_to = counted.entry() if counted else None
        says: Literal["done", "failed", "open"] | None = None
        token = decision.token
        if (
            token is None
            and not enforce
            and not refused
            and self.token_key
            and self.engine.policy.tools.get(tool)
            and (self.engine.policy.tools[tool].critical)
        ):
            # log_only: the token the policy would issue, recorded and not applied
            token = issue_token(self.token_key, tool=tool, args=arguments, session=sid)
        if token:
            receipt["token_nonce"] = _token_nonce(token)
        if refused and repinned is not None and repinned[1] is not None and rule == repinned[0].rule:
            done = Outcome(error=repinned[1])
        elif refused:
            done = _refusal(outcome, rule, reason, decision.approval_request)
        elif own:
            assert asked is not None  # it was decided
            try:
                done = await self.earlier.answer(cred, session, asked, headers, receipt)
            except (SessionBusy, StateUnavailable, SpoolError) as exc:
                if isinstance(exc, SpoolError):
                    self._stop(exc)
                return Outcome(error=(503, "sessions_unavailable", str(exc)))
        else:
            try:
                # on disk before the call can have an effect; in a thread, so the loop goes on
                lookup = self._reconcile_entry(tool, arguments, headers)
                await asyncio.to_thread(self.intents.open, rid, receipt, lookup, adds_to)
            except SpoolError as exc:
                self._stop(exc)
            if self.broken:  # now, or while the intent was written: the call does not go out
                self.intents.done(rid)
                await self._give_back(adds_to, str(rid))
                return Outcome(error=(503, "gateway_stopped", STOPPED))
            if self.no_signer:
                self.intents.done(rid)
                await self._give_back(adds_to, str(rid))
                return Outcome(error=(503, "signer_unavailable", NO_SIGNER))
            sent_at = time.time()
            on_its_way = {"tool": tool, "sent_at": sent_at, **(lookup or {})}
            if leaves := self._on_its_way(str(rid), on_its_way, self._timeout(tool)):
                try:  # before it leaves, or another copy could say "done" while this one is under way
                    await self.changes.open(*leaves)
                except StateUnavailable as exc:
                    self.intents.done(rid)
                    await self._give_back(adds_to, str(rid))
                    return Outcome(error=(503, "sessions_unavailable", str(exc)))
            contested: Literal["contested", "unsure"] | None = None
            began = time.monotonic()
            try:
                if self.stop.now is not None:  # the last look before it leaves
                    raise _StoppedMeanwhile
                self.under_way.add(str(rid))
                with self.metrics.tool(tool):
                    if route is not None:
                        done = await self._call_route(
                            route, tool, arguments, headers, token, receipt, session, rid
                        )
                    else:
                        assert mcp is not None
                        done = await self._call_mcp(
                            mcp[0], tool, arguments, headers, token, context, receipt, session, rid, offer
                        )
                up = receipt["upstream"]
                went_well = 200 <= (up["status"] or 0) < 300 and not (up.get("tool_error") or up.get("asked"))
                running = done.task is not None
                says = self._says(tool, spec, done, up["status"], arguments) if went_well else None
                says = "open" if running else says
                if says == "done" and said_no and _any_answer_is_a_yes(spec):
                    # a tool can answer a no like a yes, and nothing here tells the two apart
                    says, went_well, done.note = None, False, SAY_DECLINED
                if says == "done" and lookup is not None:
                    contested = await self._contested(str(rid), on_its_way)
                    says = "open" if contested else says
                accepted = says == "open"
                follows = spec is not None and spec.reconcile is not None and spec.reconcile.follows
                if running:
                    up["unknown"] = True
                    receipt["reason"] = "; ".join(filter(None, [receipt["reason"], STARTED]))[:1000]
                elif accepted and spec is not None and (follows or spec.answer is not None):
                    up["unknown"] = True  # with a status beside it: answered, and what became of it is open
                    why = ACCEPTED if follows else NOT_SHOWN
                    if up["status"] != 202 and spec.reconcile is not None and spec.reconcile.decides:
                        why = RECORD_DECIDES
                    why = {"contested": CONTESTED, "unsure": UNSURE}.get(contested or "", why)
                    receipt["reason"] = "; ".join(filter(None, [receipt["reason"], why]))[:1000]
                elif says == "failed":
                    up["tool_error"], went_well = True, False
                    receipt["reason"] = "; ".join(filter(None, [receipt["reason"], NOT_DONE]))[:1000]
                if says is not None and not running:
                    done = _in_plain_codes(done, says)
                    done.note = SAY_RECORD[contested] if contested else done.note
                if lookup is not None and not running:  # then its answer is still to come
                    lookup = self._with_the_answers(tool, lookup, done if accepted else None)
                if once and went_well:
                    session.carried_out[once] = session.carried_out.get(once, False) or not accepted
                if outcome == "ALLOW" and asked is not None and not running:
                    done = self._held_back(tool, asked, done, receipt)
                if done.question is not None:
                    mine = once if first else ""
                    done = await self._now_asked(cred, session, rid, tool, arguments, mine, done)
            except _StoppedMeanwhile:
                accepted = False
                receipt |= {
                    "decision": "BLOCK",
                    "reason": f"{AGENT_STOPPED}: {SAY_STOPPED}",
                    "approval_id": None,
                    "token_nonce": None,
                }
                refused, done = True, _refusal("BLOCK", AGENT_STOPPED, SAY_STOPPED)
            except Exception as exc:  # noqa: BLE001 - whatever it was, the call may have gone out
                accepted = False
                lookup = lookup and self._with_the_answers(tool, lookup, None)
                log.exception("call to %s failed inside the gateway", tool)
                _unknown(receipt, f"gateway error: {type(exc).__name__}", began)
                done = Outcome(error=(502, "gateway_error", "the call failed inside the gateway"))
            up = receipt["upstream"]
            made = {"tool": tool, "context": receipt["context"], "sent_at": sent_at, **(lookup or {})}
            made |= self.earlier.whose(receipt)
            if up.get("unknown"):
                leaves = self._on_its_way(str(rid), made)
                if leaves and contested != "unsure":  # it was asked a moment ago, and was away
                    with contextlib.suppress(StateUnavailable, TimeoutError):  # it stays open a little longer
                        async with asyncio.timeout(COPIES_S):
                            await self.changes.open(*leaves)
            elif lookup is not None:
                await self._over(str(rid), made, done=says == "done")
            if says == "done" and lookup is not None:
                await self._again_later(str(rid), made)
            if up.get("unknown") and (lookup is not None or done.task is not None):
                # sent, and no answer or none that says it is done: looked up in the system of record like
                # a call a crash cut short; listed before its receipt is signed, as on restart
                self._in_call.add(str(rid))
                self._looked[str(rid)] = time.time() if done.task else 0.0  # it was just asked for
                entry = {
                    **made,
                    **({"accepted": True} if accepted else {}),
                    **({"shown": True} if accepted and self._shows(spec, done, up, arguments) else {}),
                    **({"counted": adds_to} if adds_to else {}),
                    **({"task": done.task} if done.task else {}),
                }
                try:
                    await asyncio.to_thread(self.unresolved.add, str(rid), entry)
                except SpoolError as exc:  # then its receipt cannot be signed yet either
                    self._stop(exc)
                    self.unlisted[str(rid)] = entry
            if up.get("unknown"):
                self.earlier.keep(str(rid), receipt, entry, sent_at)
        try:
            done.receipt_id = await self._sign(receipt, session, rid)
            self.intents.done(rid)
            if _did_nothing(receipt["upstream"], says):  # and signed, or a crash could give it back twice
                await self._give_back(adds_to, str(rid))
            if entry is not None and done.open and done.task is None:
                allowed = self._timeout(tool)
                await self._look_now(
                    {"receipt_id": str(rid), **entry},
                    allowed - (time.monotonic() - began),
                    done,
                    receipt["upstream"]["status"],
                    session,
                    once,
                )
            if receipt["upstream"].get("unknown"):
                if entry is None or (self.unresolved.has(str(rid)) and str(rid) not in self._waiting):
                    may = self.earlier.offered and await self._may_ask_later(cred, session, subject)
                    await self.earlier.left_open(str(rid), tool, done, may)
                else:  # what became of it is in this very answer
                    self.earlier.mine.pop(str(rid), None)
        except NoSignature:
            return Outcome(error=(503, "signer_unavailable", SENT_UNSIGNED if _left(receipt) else NO_SIGNER))
        except SpoolError:
            return Outcome(error=(503, "gateway_stopped", SENT_UNWRITTEN if _left(receipt) else STOPPED))
        finally:  # without a signature nothing is looked up until it is signed
            if not any(w.receipt_id == rid for w in self.unsigned):
                self.unlisted.pop(str(rid), None)  # nobody waits for it: its agent has gone, or it is signed
            self._in_call.discard(str(rid))
            self.under_way.discard(str(rid))
        done.decision = receipt["decision"]
        # a stopped agent can do nothing now, and has just been told so
        if not own and rule != AGENT_STOPPED and self.earlier.has_news(cred, session):
            self.earlier.remind(done, await self._may_ask_later(cred, session, subject))
        return done

    async def _may_ask_later(self, cred: Any, session: Session, subject: Subject | None) -> bool:
        """Whether the gateway would answer this agent now if it asked what became of its earlier calls. The
        policy decides that as it would decide the call, with a copy of what the session did: nothing is
        counted and nothing is signed. What cannot be read now is no reason to say no."""
        if self.config.mode != "enforce":
            return True  # what the policy says is only written down
        guard = copy.deepcopy(replace(session.guard, later={})) if session.known else None
        ctx = _asks_as(session, subject, session.facts)
        d = self.engine.check_tool(earlier.TOOL, {}, ctx, guard)
        if d.wants_totals:
            where = self._where(earlier.TOOL, ctx.principal)
            try:
                async with self._turn(cred, session) as turn:
                    now, ledgers = await turn.totals(dict(where.values()))
            except (SessionBusy, StateUnavailable, SpoolError):
                return True
            used = {n: v.used(now) for n, (k, _) in where.items() if (v := ledgers[k])}
            d = self.engine.check_tool(earlier.TOOL, {}, replace(ctx, totals=used), guard)
        return d.outcome == "ALLOW"

    async def _call_route(
        self,
        route: Route,
        tool: str,
        arguments: dict[str, Any],
        headers: Mapping[str, str],
        token: str | None,
        receipt: dict[str, Any],
        session: Session,
        receipt_id: UUID | None = None,
    ) -> Outcome:
        started = time.monotonic()
        try:
            r = await self.upstream(route, arguments, headers, token, receipt_id)
        except _BadPath as exc:
            receipt["decision"], receipt["reason"] = "BLOCK", f"argument_invalid: {exc.args[0]}"
            return Outcome(error=(400, "argument_invalid", str(exc.args[0])))
        except KeyError as exc:
            receipt["decision"], receipt["reason"] = "BLOCK", f"argument_missing: {exc.args[0]}"
            return Outcome(error=(400, "argument_missing", f"{exc.args[0]} is required"))
        except (httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ConnectError) as exc:
            # no connection, so the call was never sent: it had no effect
            receipt["reason"] = f"upstream unreachable: {type(exc).__name__}"
            return Outcome(error=(502, "upstream_unreachable", "the tool is unreachable"))
        except httpx.TimeoutException:
            _unknown(receipt, "upstream timeout", started)
            return Outcome(error=(504, "upstream_timeout", "the tool did not answer"))
        except TooLarge as exc:
            receipt["reason"] = f"{exc}: not read"
            receipt["upstream"] = {
                "status": exc.response.status_code,
                "latency_ms": int((time.monotonic() - started) * 1000),
                "result_digest": None,
                "attestation": _attestation(exc.response.headers.get(ATTESTATION_HEADER)),
            }
            too_large = (502, "upstream_too_large", f"the call was made, but {exc}")
            return Outcome(error=too_large, headers=exc.response.headers)
        except httpx.HTTPError as exc:
            _unknown(receipt, f"upstream connection lost: {type(exc).__name__}", started)
            return Outcome(error=(502, "upstream_unreachable", "the tool is unreachable"))
        content = r.content
        receipt["upstream"] = {
            "status": r.status_code,
            "latency_ms": int((time.monotonic() - started) * 1000),
            "result_digest": _digest_of_body(content),
            "attestation": _attestation(r.headers.get(ATTESTATION_HEADER)),
        }
        if r.status_code in route.empty_status:  # left out otherwise: an older platform refuses it
            receipt["upstream"]["empty"] = True
        if r.is_success and self.observer is not None:
            with contextlib.suppress(ValueError):  # not JSON: nothing to observe
                payload = r.json()
                self._observe(tool, arguments, payload, session)
        kind = r.headers.get("content-type", "application/json")
        return Outcome(answer=Answer(r.status_code, content, {"content-type": kind}), headers=r.headers)

    async def _call_mcp(
        self,
        upstream: McpUpstream,
        tool: str,
        arguments: dict[str, Any],
        headers: Mapping[str, str],
        token: str | None,
        context: dict[str, Any],
        receipt: dict[str, Any],
        session: Session,
        rid: UUID,
        offer: Offer,
    ) -> Outcome:
        meta: dict[str, Any] = {}
        if context["trace_id"]:  # the agent's trace goes on to the server's spans (SEP-414)
            meta["traceparent"] = f"00-{context['trace_id']}-{context['span_id']}-01"
        if token:
            meta[META_TOKEN] = token
        started = time.monotonic()
        if offer.kinds is not None and not upstream.server.question_links:
            offer = replace(offer, kinds=offer.kinds - {"url"})
        now: TaskNow | None = None
        task: dict[str, Any] | None = None
        try:
            answer = await upstream.ask(tool, arguments, meta, headers, offer)
            if isinstance(answer, Started):
                task = self._task(upstream, tool, arguments, headers, answer, offer.said_no)
                try:  # before anything else: a gateway that stops now can still ask for it
                    await asyncio.to_thread(self.intents.started, rid, task)
                except (OSError, ValueError) as exc:
                    log.error("the number of work that has started is not on disk: %s", exc)
                until = started + upstream.server.timeout_s
                now = await self._wait_for(upstream, task, headers, until, answer.over)
        except UpstreamError as exc:
            status, code, why = _UPSTREAM_ERRORS[exc.kind]
            if exc.kind == "asked":
                receipt["upstream"] |= {"status": 200, "latency_ms": _ms(started), "asked": True}
                receipt["reason"] = "; ".join(filter(None, [receipt["reason"], ASKED_NOBODY]))[:1000]
                log.warning("%s asked for something that cannot be passed on: %s", tool, exc.message)
                return Outcome(error=(status, code, SAY_ASKS_USER if exc.of_user else SAY_ASKS))
            if exc.unknown:  # sent, and no answer that says what became of it: the call may have run
                _unknown(receipt, f"{why}: {exc.message}", started)
            else:
                receipt["reason"] = f"{why}: {exc.message}"[:1000]
            return Outcome(error=(status, code, exc.message))
        # 200: the MCP server answered; whether the tool succeeded is in the result
        up = receipt["upstream"] = {
            "status": 200,
            "latency_ms": _ms(started),
            "result_digest": None,
            "attestation": None,
        }
        if isinstance(answer, types.InputRequiredResult):
            up |= {"result_digest": _result_digest(answer), "asked": True}
            receipt["reason"] = "; ".join(filter(None, [receipt["reason"], ASKED]))[:1000]
            return Outcome(question=answer)
        if now is not None and now.over:
            said = f"the work was {now.status}" + (f": {now.why}" if now.why else "")
            failed = types.CallToolResult(content=[types.TextContent(type="text", text=said)], is_error=True)
            result = now.result or failed
        elif task is not None:
            text = SAY_WAITS if now is not None and now.status == "input_required" else SAY_STARTED
            words = types.CallToolResult(content=[types.TextContent(type="text", text=text)])
            return Outcome(result=words, task=task, open=True)
        else:
            assert isinstance(answer, types.CallToolResult)
            result = answer
        up["result_digest"] = _result_digest(result)
        if result.is_error:
            receipt["upstream"]["tool_error"] = True
            said = "the tool reported an error"
            receipt["reason"] = (f"{receipt['reason']}; {said}" if receipt["reason"] else said)[:1000]
        elif self.observer is not None and (payload := _result_payload(result)) is not None:
            self._observe(tool, arguments, payload, session)
        return Outcome(result=result)

    def _task(
        self,
        upstream: McpUpstream,
        tool: str,
        arguments: Mapping[str, Any],
        headers: Mapping[str, str],
        started: Started,
        said_no: bool,
    ) -> dict[str, Any]:
        """What is kept of work that goes on: its number, the headers that its server gets from the agent's
        call, the arguments that its result is compared with, and whether it began after the user's no."""
        shows = upstream.server.tools[tool].answer
        wanted = (shows.asked if shows else set()) - set(self._secret_args(tool))
        forwarded = {h.lower(): v for h, v in upstream.forwarded(headers).items()}
        return {
            "id": started.task_id,
            "every_s": started.every_s,
            "headers": forwarded,
            "asked": {a: arguments.get(a) for a in sorted(wanted)},
            **({"said_no": True} if said_no else {}),
        }

    async def _now_asked(
        self,
        cred: Any,
        session: Session,
        rid: UUID,
        tool: str,
        args: dict[str, Any],
        once: str,
        done: Outcome,
    ) -> Outcome:
        """The tool's question on its way to the agent. The session remembers it, and the agent gets a state
        of the gateway around the tool's own: the server takes every agent for the gateway, so it cannot tell
        whose answer comes back. `once`: the key that this call was the first to use, and did nothing with."""
        assert done.question is not None
        state = done.question.request_state
        try:
            async with self._turn(cred, session) as turn:
                session.is_asked(str(rid), _question_of(tool, args, state))
                if once:
                    session.guard.idempotency.pop(once, None)
                await turn.save(session.past())
        except (SessionBusy, StateUnavailable, SpoolError) as exc:
            # not told: its answer would be refused
            if isinstance(exc, SpoolError):
                self._stop(exc)
            return Outcome(error=(503, "sessions_unavailable", f"nothing was done: {exc}"))
        mine = str(rid) if state is None else f"{rid}.{state}"
        done.question = done.question.model_copy(update={"request_state": mine})
        return done

    def _says(
        self, tool: str, spec: Route | McpTool | None, done: Outcome, status: int, arguments: dict[str, Any]
    ) -> Literal["done", "failed", "open"]:
        """What a good answer says about the work. Without the tool's `answer` only HTTP 202 is known to say
        that it is not done yet. With a record that decides, no answer is a yes; one that says "failed" is a
        no as before."""
        reconcile, shows = (spec.reconcile, spec.answer) if spec else (None, None)
        yes: Literal["done", "open"] = "open" if reconcile is not None and reconcile.decides else "done"
        if status != 202:
            if shows is None:
                return yes
            said = _values(_payload(done), shows.field.split("."))
            if _all_are(said, shows.done, arguments):
                return yes
            return "failed" if _all_are(said, shows.failed, arguments) else "open"
        followed = shows is not None or (reconcile is not None and reconcile.follows)
        if not followed and tool not in self._not_followed:
            self._not_followed.add(tool)
            log.warning(
                "%s answers that it accepted a call (202). What becomes of it is not looked up: give it a "
                "`reconcile` with a `status`",
                tool,
            )
        return "open"

    @staticmethod
    def _shows(
        spec: Route | McpTool | None, done: Outcome, upstream: dict[str, Any], arguments: dict[str, Any]
    ) -> bool:
        """Whether the tool's answer shows the change where another record decides. A 202 shows what is
        planned. Without `decides` the lookup may read the record that the answer came from."""
        if spec is None or spec.answer is None or spec.reconcile is None or not spec.reconcile.decides:
            return False
        if upstream["status"] == 202:
            return False
        said = _values(_payload(done), spec.answer.field.split("."))
        return _all_are(said, spec.answer.done, arguments)

    def _with_the_answers(
        self, tool: str, lookup: dict[str, Any], done: Outcome | None
    ) -> dict[str, Any] | None:
        """The lookup with what only the call's answer has: the number the tool gave the work. None when it is
        needed and not there, as after a lost answer: then nobody but a person can ask. A first record that
        cannot be asked for is not read (`_read_first`)."""
        spec = self._spec(tool)
        if spec is None or spec.reconcile is None:
            return lookup
        if isinstance(spec.first_record, FirstRecord) and "first" in lookup:
            first = lookup["first"]
            args = self._args_with_answer(tool, spec.first_record, first["args"], done)
            lookup = {**lookup, "first": {**first, "args": args or first["args"]}}
        args = self._args_with_answer(tool, spec.reconcile, lookup["args"], done)
        return None if args is None else {**lookup, "args": args}

    def _args_with_answer(
        self, tool: str, look: Reconcile | FirstRecord, args: dict[str, Any], done: Outcome | None
    ) -> dict[str, Any] | None:
        if not (wanted := look.args_from_answer):
            return args
        if done is None:
            return None
        payload, found = _payload(done), {}
        route = self.config.tools.get(look.tool)
        for param, where in wanted.items():
            if where.startswith(HEADER):
                value: Any = done.headers.get(where.removeprefix(HEADER).strip())
            else:
                value = payload
                for key in where.split("."):
                    value = value.get(key) if isinstance(value, dict) else None
            found[param] = _id_of(value, route.path if route else "", param)
        if missing := sorted(p for p, v in found.items() if v is None):
            log.warning(
                "%s accepted a call, and its answer has no usable %s: what becomes of it is not looked up",
                tool,
                " and ".join(f"{wanted[p]!r}" for p in missing),
            )
            return None
        return {**args, **found}

    def _held_back(
        self, tool: str, asked: ExecutionContext, done: Outcome, receipt: dict[str, Any]
    ) -> Outcome:
        """The policy's `answer` rule: whose record it is shows only in the answer. One that is not the
        caller's is signed as a BLOCK, with the upstream's status, and does not reach the agent. An error
        stays an error, without its text."""
        t = self.engine.policy.tools.get(tool)
        if t is None or t.answer is None:
            return done
        payload: Any = None
        failed = done.error is not None
        if done.answer is not None:
            failed = done.answer.status >= 400
            with contextlib.suppress(ValueError):  # not JSON: nothing says whose it is
                payload = json.loads(done.answer.body)
        elif done.result is not None:
            failed = bool(done.result.is_error)
            # several blocks and no structured result: reading the first would vouch for the others
            if done.result.structured_content is not None or len(done.result.content) == 1:
                payload = _result_payload(done.result)
        d = self.engine.check_answer(tool, payload, asked)
        if d.outcome == "ALLOW":
            return done
        if failed:
            return self._without_its_text(tool, done, receipt)
        receipt["decision"], receipt["reason"] = d.outcome, f"{d.rule}: {d.reason}"[:1000]
        if self.config.mode != "enforce":
            return done
        refusal = {"code": "guardrail", "outcome": d.outcome, "rule": d.rule, "reason": d.reason}
        return Outcome(refusal={**refusal, "approval_request": None})

    def _without_its_text(self, tool: str, done: Outcome, receipt: dict[str, Any]) -> Outcome:
        """The agent hears that the tool failed, and how, but not in the upstream's words: an error text can
        name somebody else ("belongs to ..."), and nothing says whose it is. The call stays a failed one."""
        enforce = self.config.mode == "enforce"
        if done.error is not None:
            status, code, _ = done.error
            if code not in _WITH_ITS_TEXT:
                return done  # the gateway's own words
            # the receipt is kept for good, so the text does not stay in it either
            receipt["reason"] = f"{_WITH_ITS_TEXT[code]}; {TEXT_HELD}"
            return Outcome(error=(status, code, f"{_WITH_ITS_TEXT[code]}: {TEXT_HELD}")) if enforce else done
        receipt["reason"] = "; ".join(filter(None, [receipt.get("reason"), TEXT_HELD]))[:1000]
        if not enforce:
            return done
        if done.answer is not None:
            route, status = self.config.tools.get(tool), done.answer.status
            nothing = route is not None and status in route.empty_status
            said = "the tool found nothing" if nothing else f"the tool failed with HTTP {status}"
            return Outcome(answer=_error(status, "upstream_error", f"{said}: {TEXT_HELD}"))
        text = types.TextContent(type="text", text=f"the tool reported an error: {TEXT_HELD}")
        return Outcome(result=types.CallToolResult(content=[text], is_error=True))

    def _observe(self, tool: str, arguments: dict[str, Any], payload: Any, session: Session) -> None:
        """Lets the deployment's hook read facts from an answer. A hook that fails has observed
        nothing, and a check that needs the fact then blocks: the call it read is still receipted."""
        assert self.observer is not None
        try:
            self.observer(tool, arguments, payload, session)
        except Exception:  # noqa: BLE001 - the deployment's own code
            log.exception("the observer failed on the answer of %s: no fact was recorded", tool)

    def _secret_args(self, tool: str) -> list[str]:
        if (route := self.config.tools.get(tool)) is not None:
            return route.secret_args
        return self.mcp_tools[tool][1].secret_args if tool in self.mcp_tools else []

    async def close(self, sid: str, headers: Mapping[str, str]) -> Answer:
        headers = {k.lower(): v for k, v in headers.items()}
        cred = self._credential(headers)
        if cred is None:
            return _error(401, "unauthenticated", "unknown agent credential")
        try:
            session = self._session(cred, sid)
        except StateUnavailable as exc:
            return _error(503, "sessions_unavailable", str(exc))
        context = self._context(headers, session)
        try:
            rid = await self._sign(
                {"kind": "close", "context": context, "calls": session.calls, "last_seq": session.last_seq}
            )
        except NoSignature:
            return _error(503, "signer_unavailable", NO_SIGNER)
        except SpoolError:
            return _error(503, "gateway_stopped", "receipts cannot be written right now: close it later")
        return _json_body(200, {"receipt_id": rid, "calls": session.calls})

    # ------------------------------------------------------------------ the way around it (ADR-0045)

    def unknown_probe(self, headers: Mapping[str, str]) -> Answer | None:
        return _not_with(self.probe_token, headers, "boundary")

    def unknown_reader(self, headers: Mapping[str, str]) -> Answer | None:
        """The refusal of a request for the metrics."""
        return _not_with(self.metrics_token, headers, "metrics")

    async def begin_probe(self) -> Answer:
        assert self.boundary is not None
        return _json_body(200, await self.boundary.targets())

    async def end_probe(self, check: str, reached: Mapping[str, bool]) -> Answer:
        assert self.boundary is not None
        if (result := await self.boundary.conclude(check, reached)) is None:
            return _error(409, "no_such_check", "the check is not open: begin again")
        if not await self.checkpoint(result):
            return _error(503, "gateway_stopped", "the result cannot be signed")
        if not closed(result):
            log.error("the agent can go around this gateway: %s", json.dumps(result))
        return _json_body(200, result)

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

    async def state(self) -> str:
        """Whether a call would be taken now: "ok", or why not. A gateway that has no room for one more is
        ready: sent elsewhere, its calls would fill the next one."""
        said = str(self.health()["status"])
        if said == "ok" and not await self._sessions_there():
            return "sessions_unavailable"
        return said

    async def _sessions_there(self) -> bool:
        """Asked at most every `STATE_S`, however often somebody wants to know."""
        async with self._asking:
            at, there = self._there
            if time.monotonic() - at >= STATE_S:
                there = await self.store.there()
                self._there = (time.monotonic(), there)
            return there

    def health(self) -> dict[str, Any]:
        return {
            "status": "stopped" if self.broken else "no_signer" if self.no_signer else "ok",
            "needs_restart": self.needs_restart,
            "gateway_id": self.config.gateway_id,
            "mode": self.config.mode,
            "seq": self.chain.seq,
            "backlog_bytes": self.spool.backlog(),
            "unresolved": self.unresolved.count(),
            "second_looks": len(self.again.held),
            "unsigned": len(self.unsigned),
            "rejected": self.rejected,
            "tools_changed": self.changed_tools(),
            "agent_stopped": self.stop.now.at.isoformat() if self.stop.now else None,
        }


@cache
def _trusted() -> ssl.SSLContext:
    """The certificates an upstream is checked against, read once: it takes 3 ms."""
    return httpx.create_ssl_context()


_NOTHING: Any = object()


def _left(receipt: Mapping[str, Any]) -> bool:
    """Whether the call was sent to its tool. What the gateway answers itself has a status of its own."""
    up = receipt["upstream"]
    return receipt["tool"] != earlier.TOOL and (up["status"] is not None or bool(up.get("unknown")))


def _did_nothing(upstream: Mapping[str, Any], says: str | None) -> bool:
    """Whether it is known that a call changed nothing: it never left, the tool refused the request, or its
    answer says so. An error of the tool's own (5xx, an MCP tool error) can come after half of the work."""
    status = upstream["status"]
    if status is None:
        return not upstream.get("unknown")
    return bool(upstream.get("asked")) or says == "failed" or 400 <= status < 500


def _question_of(tool: str, arguments: dict[str, Any], state: str | None) -> str:
    """What an answer has to belong to: this call, and the tool's state as it gave it."""
    whole = rc.jcs([tool, rc.args_digest(arguments), state])
    return "sha256:" + hashlib.sha256(whole).hexdigest()


def _and(words: Iterable[str]) -> str:
    return " and ".join(sorted(words))


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _names_one(value: Any) -> bool:
    """Whether a lookup by this value asks for one thing. The agent chose it."""
    return isinstance(value, str | int | float) and not isinstance(value, bool) and str(value).strip() != ""


def _asks_as(session: Session, subject: Subject | None, facts: dict[str, Any]) -> ExecutionContext:
    """Who asks, for the policy. A verified user counts for the calls that carry the token, not for the
    session."""
    mine = subject.principal if subject else {}
    return ExecutionContext(
        session=session.id,
        tenant=session.tenant or (subject.tenant if subject else None) or UNKNOWN_TENANT,
        authenticated=session.authenticated or bool(mine),
        principal={**session.principal, **mine},
        facts=facts,
        scopes=frozenset(subject.scope) if subject else None,
    )


def _can_be_asked(look: Reconcile | FirstRecord | None, args: Mapping[str, Any]) -> bool:
    return look is not None and all(_names_one(args.get(p)) for p in (*look.args, *look.args_from_answer))


def _any_answer_is_a_yes(spec: Route | McpTool | None) -> bool:
    """Whether the config has nothing that tells a yes from a no: no `answer`, and no record that decides."""
    return (
        spec is not None
        and spec.answer is None
        and not (spec.reconcile is not None and spec.reconcile.decides)
    )


def _payload(done: Outcome) -> Any:
    """What a tool answered, read. None when it is not JSON, too large, or an error."""
    if done.answer is not None:
        with contextlib.suppress(ValueError):
            return json.loads(done.answer.body)
    return _result_payload(done.result) if done.result is not None else None


def _id_of(value: Any, path: str, param: str) -> str | None:
    """The id in what an answer gave. Of an address (`https://…/jobs/7`, `/jobs/7`) it is the part where the
    lookup's own path has `{param}`, else the last one. The rest of the address is not used."""
    if not _names_one(value):
        return None
    text = str(value)
    if "://" in text or text.startswith("/"):
        try:
            at = urlsplit(text).path.rstrip("/")
        except ValueError:
            return None
        if f"{{{param}}}" in path:
            parts = PLACEHOLDER.split(path.rstrip("/"))  # text, name, text, name, …
            like = "".join(
                re.escape(p) if i % 2 == 0 else "([^/]+)" if p == param else "[^/]+"
                for i, p in enumerate(parts)
            )
            m = re.search(like + "$", at)
            text = unquote(m.group(1)) if m else ""
        else:
            text = unquote(at.rpartition("/")[2])
    return text if text.strip() and len(text) <= MAX_ID and text.isprintable() else None


def _values(data: Any, keys: list[str]) -> list[Any]:
    """What an answer has at `a.b`, of each entry where there is a list on the way. An entry without it
    counts as None, so that it does not get lost beside the others."""
    if isinstance(data, list):
        return [v for x in data for v in _values(x, keys)]
    if not keys:
        # a configuration names states as text; some APIs answer with `done: true` or a number
        return [json.dumps(data) if isinstance(data, bool | int) else data]
    return _values(data.get(keys[0]), keys[1:]) if isinstance(data, dict) else [None]


def _entries(data: Any, status: LookupStatus) -> list[tuple[list[Any], list[Any]]]:
    """(what `field` says, what `failed_if` says) of each entry of a lookup's answer. They belong together up
    to where their paths part: with several parcels the label of one says nothing about another's address."""
    field = status.field.split(".")
    if status.failed_if is None:
        return [([v], []) for v in _values(data, field)]
    other = status.failed_if.field.split(".")
    shared = len(os.path.commonprefix([field, other]))
    found = _parts(data, field[:shared])
    return [(_values(e, field[shared:]), _values(e, other[shared:])) for e in found]


def _parts(data: Any, keys: list[str]) -> list[Any]:
    """Every entry at a path, through lists."""
    if isinstance(data, list):
        return [v for x in data for v in _parts(x, keys)]
    if not keys:
        return [data]
    return _parts(data.get(keys[0]), keys[1:]) if isinstance(data, dict) else [None]


def _says_of(
    entry: tuple[list[Any], list[Any]], status: LookupStatus, asked: dict[str, Any]
) -> Literal["done", "failed", "ruled_out", "open"]:
    said, beside = entry
    if said and all(any(_is(s, d, asked) for d in status.done) for s in said):
        return "done"
    if said and all(any(_is(s, f, asked) for f in status.failed) for s in said):
        return "failed"
    if status.failed_if and any(_is(s, o, asked) for s in beside for o in status.failed_if.one_of):
        return "ruled_out"
    return "open"


def _half_done(outcome: str, entry: Mapping[str, Any], first: FirstRead | None) -> bool:
    """The change is in the first record, and the record that decides says that the work was not done. Where
    the first record was not read, there is only what the tool's own answer said."""
    if outcome not in _NOT_DONE:
        return False
    return bool(entry.get("shown")) if first is None or first.shows is None else first.shows


def _reconciled(
    entry: Mapping[str, Any], outcome: str, lookup: dict[str, Any], half_done: bool, first: FirstRead | None
) -> dict[str, Any]:
    """The receipt of what became of a call. What an older platform does not know is left out when it says
    nothing."""
    return {
        "kind": "reconcile",
        "context": entry["context"],
        "tool": entry["tool"],
        "reconciles": entry["receipt_id"],
        "outcome": "not_committed" if outcome == "ruled_out" else outcome,
        "lookup": lookup,
        **({"half_done": True} if half_done else {}),
        **({"first_record": first.evidence} if first is not None and first.evidence is not None else {}),
    }


def _shows_it(spec: FirstRecord, data: Any, asked: dict[str, Any]) -> bool | None:
    """Whether a first record has what the call asked for. None: it is not the answer to that. A record
    without the field is none either, or a wrong name in the configuration would read as "not changed"."""
    if not isinstance(data, dict) or spec.found not in data:
        return None
    if not data[spec.found]:
        return False
    keys = spec.status.field.split(".")
    if not _has(data, keys):
        return None
    return _all_are(_values(data, keys), spec.status.done, asked)


def _has(data: Any, keys: list[str]) -> bool:
    """Whether every entry at a path has the field, whatever is in it. Where there is no entry, none is
    without it."""
    if not keys:
        return True
    if isinstance(data, list):
        return all(_has(x, keys) for x in data)
    return isinstance(data, dict) and keys[0] in data and _has(data[keys[0]], keys[1:])


def _all_are(said: list[Any], wanted: list[str], arguments: dict[str, Any]) -> bool:
    return bool(said) and all(any(_is(s, w, arguments) for w in wanted) for s in said)


def _is(said: Any, wanted: str, arguments: dict[str, Any]) -> bool:
    """Whether an answer's value is the one the configuration names: a text, or `{argument}` of the call."""
    if (m := PLACEHOLDER.fullmatch(wanted)) is None:
        return bool(said == wanted)
    asked = _values(arguments.get(m[1]), [])
    return said is not None and len(asked) == 1 and bool(same_as(asked[0]) == same_as(said))  # 5 is 5.0


def _in_plain_codes(done: Outcome, says: Literal["done", "failed", "open"]) -> Outcome:
    """The agent gets the tool's answer with a code that says what it means: 202 for work that is not shown to
    be done, 422 for work that the tool refused. MCP has an error flag for the second."""
    if done.answer is not None and done.answer.status == 202:
        done.note = SAY_ACCEPTED
        return done
    if says == "done":
        return done
    if done.answer is not None:
        done.answer.status = 202 if says == "open" else 422
    elif done.result is not None and says == "failed":
        done.result = done.result.model_copy(update={"is_error": True})
    if says == "open":
        done.open, done.note = True, SAY_NOT_SHOWN
    return done


def _take_back(done: Outcome) -> None:
    """The record that the tool itself writes does not show what its answer says, so the answer is not passed
    on. With both before it a model went by the answer (docs/research/first-record.md). The note says which
    record was read, and the receipt has the digest of what the tool said."""
    if done.answer is not None:
        done.answer = _error(done.answer.status, "not_done", CONTRADICTED)
    elif done.result is not None:
        text = types.TextContent(type="text", text=CONTRADICTED)
        done.result = types.CallToolResult(content=[text], is_error=True)


def _at(facts: dict[str, Any], keys: list[str]) -> Any:
    cur: Any = facts
    for k in keys:
        if not isinstance(cur, dict) or k not in cur:
            return _NOTHING
        cur = cur[k]
    return cur


def _with(facts: dict[str, Any], keys: list[str], value: Any) -> dict[str, Any]:
    """The facts with another value at one place (`_NOTHING`: without it). What is given is not changed."""
    out, (first, *rest) = dict(facts), keys
    if rest:
        inner = facts.get(first)
        if not isinstance(inner, dict):
            if value is _NOTHING:
                return out
            inner = {}
        out[first] = _with(inner, rest, value)
    elif value is _NOTHING:
        out.pop(first, None)
    else:
        out[first] = value
    return out


@dataclass(frozen=True)
class Spot:
    """Where a fact of this call is, and which source of the configuration has it."""

    source: str  # as the configuration names it: `orders.{order_id}`
    keys: tuple[str, ...]  # `("orders", "ORD-1")`. Empty: the call names nothing it could be under
    args: Mapping[str, Any] = field(compare=False)  # what the source is asked with


def _binds(source: str, keys: list[str]) -> dict[str, str] | None:
    """What a source has to be asked with to read what is there: of `orders.{order_id}` for
    `orders / ORD-1 / tenant_id` that `order_id` is ORD-1. None: it is not under this source."""
    parts = source.split(".")
    out: dict[str, str] = {}
    if len(parts) > len(keys):
        return None
    for part, key in zip(parts, keys, strict=False):
        name = part[1:-1] if part.startswith("{") and part.endswith("}") else None
        if name is None and part != key or name is not None and out.setdefault(name, key) != key:
            return None
    return out


def _alike(path: str, fact: str) -> bool:
    """Whether the two may stand for the same place: a placeholder can be anything."""
    pairs = zip(path.split("."), fact.split("."), strict=False)
    return all(a == b or a.startswith("{") or b.startswith("{") for a, b in pairs)


def _under(path: str, fact: str) -> bool:
    """Whether the policy's fact is one of those under `path`: `orders.{order_id}` has its `.currency`."""
    return fact == path or fact.startswith(path + ".")


def _text(value: Any) -> str | None:
    """A `_meta` value the gateway reads: a non-empty string of reasonable size, else nothing."""
    return value if isinstance(value, str) and 0 < len(value) <= 256 else None


def _token_nonce(token: str) -> str | None:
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
