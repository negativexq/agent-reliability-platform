"""Signed tool receipts (ADR-0021): what a tool gateway saw and decided, in a form the platform
can verify but not forge.

- A receipt or a checkpoint is a JSON payload in a DSSE envelope, signed with Ed25519 over the
  pre-authentication encoding of its type and its bytes. The signature covers the bytes as they
  were sent, so nobody has to agree on how to re-serialize JSON.
- Receipts from one gateway form a hash chain: `seq` counts up from 1 and `prev` is the digest
  of the previous envelope (`envelope_digest`). A checkpoint names the chain's tip, so receipts
  that were never sent show up as a gap.
- Argument digests are the one place canonical JSON is needed, because the platform computes
  the same digest from the agent's span: they use RFC 8785 (`jcs`).

No platform dependency: a gateway uses `ReceiptChain` to sign, the platform `open_envelope` to
verify.
"""

import base64
import binascii
import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from agentrel_guardrails.policy import OUTCOMES
from agentrel_guardrails.vault import Signer

RECEIPT_TYPE = "application/vnd.agentrel.tool-receipt+json"
CHECKPOINT_TYPE = "application/vnd.agentrel.gateway-checkpoint+json"
PAYLOAD_TYPES = (RECEIPT_TYPE, CHECKPOINT_TYPE)
ALGORITHM = "ed25519"
MAX_PAYLOAD_BYTES = 64 * 1024
MAX_SAFE_INTEGER = 2**53

Digest = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
KeyId = Annotated[str, Field(pattern=r"^[A-Za-z0-9._:/-]{1,128}$")]
GatewayId = Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,64}$")]
Short = Annotated[str, Field(max_length=256)]


class ReceiptError(Exception):
    """`code`: invalid_envelope, unsupported_type, unknown_key, bad_signature, invalid_payload,
    key_mismatch."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# ------------------------------------------------------------------ RFC 8785 (JCS)


def _number(x: float) -> str:
    """ECMAScript Number-to-String (RFC 8785 §3.2.2.3) from the shortest round-trip digits."""
    if not math.isfinite(x):
        raise ReceiptError("invalid_payload", "NaN and Infinity have no JSON form")
    if x == 0:
        return "0"
    sign = "-" if x < 0 else ""
    mantissa, _, exp = repr(abs(x)).partition("e")
    whole, _, frac = mantissa.partition(".")
    raw = whole + frac
    lead = len(raw) - len(raw.lstrip("0"))
    digits = raw.strip("0")
    n = len(whole) + (int(exp) if exp else 0) - lead  # value = 0.<digits> × 10^n
    k = len(digits)
    if k <= n <= 21:
        text = digits + "0" * (n - k)
    elif 0 < n <= 21:
        text = f"{digits[:n]}.{digits[n:]}"
    elif -6 < n <= 0:
        text = "0." + "0" * -n + digits
    else:
        e = n - 1
        text = digits[0] + (f".{digits[1:]}" if k > 1 else "") + f"e{'+' if e >= 0 else '-'}{abs(e)}"
    return sign + text


def _jcs(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return json.dumps(value)
    if isinstance(value, int):
        if abs(value) > MAX_SAFE_INTEGER:
            raise ReceiptError(
                "invalid_payload", f"integer {value} is beyond what a JSON number keeps exactly"
            )
        return str(value)
    if isinstance(value, float):
        return _number(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list | tuple):
        return "[" + ",".join(_jcs(v) for v in value) + "]"
    if isinstance(value, dict):
        if not all(isinstance(k, str) for k in value):
            raise ReceiptError("invalid_payload", "object keys must be strings")
        keys = sorted(value, key=lambda k: k.encode("utf-16-be", "surrogatepass"))
        return "{" + ",".join(f"{json.dumps(k, ensure_ascii=False)}:{_jcs(value[k])}" for k in keys) + "}"
    raise ReceiptError("invalid_payload", f"{type(value).__name__} has no JSON form")


def jcs(value: Any) -> bytes:
    """RFC 8785 canonical JSON, UTF-8."""
    try:
        return _jcs(value).encode()
    except UnicodeEncodeError as exc:
        raise ReceiptError("invalid_payload", "strings must be valid Unicode") from exc


def args_digest(args: Mapping[str, Any]) -> str:
    """Digest of tool arguments as the gateway received them; the platform recomputes it from the
    agent's span to compare the two."""
    return "sha256:" + hashlib.sha256(jcs(dict(args))).hexdigest()


# ------------------------------------------------------------------ payloads


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Actor(_Strict):
    """Who called: from the credential the gateway verified, never from the agent's own claim."""

    agent_id: Short
    version_id: Short | None = None
    artifact_digest: Short | None = None
    credential_id: Short


class Subject(_Strict):
    """Who the call was for. `verified` (ADR-0034): the user is the one a token names that the
    gateway verified; false: the agent said so. None: the gateway verifies no users, or is from
    before it could, and it is the agent's word as well."""

    end_user: Short | None = None  # hashed
    tenant: Short | None = None
    verified: bool | None = None
    iss: Short | None = None
    actor: Short | None = None  # the token's `act.sub`
    scope: Annotated[list[Short], Field(max_length=64)] | None = None
    token_digest: Digest | None = None  # never the token
    # the thumbprint of the key the token is bound to; the caller proved to hold it (RFC 9449)
    proof_key: Short | None = None
    # who `actor` had its rights from, the nearest first: a record, no access was decided with it
    delegation: Annotated[list[Short], Field(min_length=1, max_length=8)] | None = None

    def model_post_init(self, _: Any) -> None:
        named = (self.iss, self.actor, self.scope, self.token_digest)
        if self.verified and (self.end_user is None or None in named):
            raise ValueError("a verified user comes with its issuer, actor, scope and token digest")
        if not self.verified and any(x is not None for x in (*named, self.delegation, self.proof_key)):
            raise ValueError(
                "only a verified user has an issuer, actor, scope, token digest, delegation or proof key"
            )


class CallContext(_Strict):
    execution_id: Short | None = None
    session_id: Short | None = None
    trace_id: Short | None = None
    span_id: Short | None = None
    tool_call_id: Short | None = None  # gen_ai.tool.call.id


class Upstream(_Strict):
    status: int | None = None
    latency_ms: int | None = Field(default=None, ge=0)
    result_digest: Digest | None = None
    attestation: dict[str, Any] | None = None  # the upstream's own signature, if it gives one
    # the gateway sent the call and saw no answer (a timeout, or it stopped mid-call): the call
    # is on record though its result is not. With a `status` beside it, the tool answered that it accepted
    # the call and not that it is done (202). A reconcile receipt says what became of either
    unknown: bool = False
    # the server answered and the tool reported a failure (an MCP result with isError): the
    # protocol succeeded, the call did not
    tool_error: bool = False
    # a lookup that found nothing: the route's operator says that this status (404, 410) means that
    empty: bool = False
    # the tool answered with a question and did nothing yet (ADR-0069). The answer comes with another call
    asked: bool = False


class _Chained(_Strict):
    v: Literal[1]
    receipt_id: UUID
    gateway_id: GatewayId
    key_id: KeyId
    seq: int = Field(ge=1)
    prev: Digest | None
    at: AwareDatetime

    def model_post_init(self, _: Any) -> None:
        if (self.seq == 1) != (self.prev is None):
            raise ValueError("prev is empty exactly for the first receipt (seq 1)")


class Lookup(_Strict):
    """A call the gateway made to the system of record itself: to find out what became of a call, or a
    fact it had to decide with."""

    tool: Annotated[str, Field(min_length=1, max_length=128)]
    status: int | None = None
    result_digest: Digest | None = None
    attestation: dict[str, Any] | None = None  # the upstream's signature over its answer


class FirstRecord(_Strict):
    """The record that the tool itself writes, as the gateway read it when another one had decided that the
    work was not done (ADR-0067). `shows`: whether it has what the call asked for; none, it could not be read,
    and `half_done` is then only what the tool said. It may have had that before the call."""

    tool: Annotated[str, Field(min_length=1, max_length=128)]
    status: int | None = None
    result_digest: Digest | None = None
    shows: bool | None = None


class CallReceipt(_Chained):
    kind: Literal["call"]
    mode: Literal["enforce", "log_only"]
    act: Actor
    sub: Subject = Subject()
    context: CallContext
    tool: Annotated[str, Field(min_length=1, max_length=128)]
    args_digest: Digest
    args_preview: dict[str, Any] = {}
    policy_digest: Digest
    decision: Literal[OUTCOMES]  # type: ignore[valid-type]
    reason: Annotated[str, Field(max_length=1000)] = ""
    approval_id: Short | None = None
    token_nonce: Short | None = None
    upstream: Upstream = Upstream()
    enforced: bool
    # what the session had seen before this call (`reads_private`, `untrusted_input`), when the policy
    # has a `session_risk` rule; [] is nothing, None is no rule
    session_taint: Annotated[list[Short], Field(max_length=8)] | None = None
    # facts the policy needed and the session had not seen, read by the gateway for this decision. A call can
    # name 20 records, and each may have several sources. A platform from before ADR-0073 takes 20 in all
    facts_read: Annotated[list[Lookup], Field(max_length=100)] | None = None
    # the call whose question (`upstream.asked`) this one brings the answer to
    answers: UUID | None = None


class CloseReceipt(_Chained):
    """Ends an execution or session: how many calls the gateway saw for it.

    `reason: crashed` is signed by a gateway restarting after it stopped with a call of the
    session in flight: every call the gateway made for the session before it stopped is in the
    chain before this receipt (`calls` counts those that were in flight). A gateway forgets its
    sessions when it stops, so a later close of the same session counts only the calls after."""

    kind: Literal["close"]
    context: CallContext
    calls: int = Field(ge=0)
    last_seq: int | None = Field(default=None, ge=1)
    reason: Literal["crashed"] | None = None


class StartReceipt(_Chained):
    """The gateway process started over an existing chain. A gateway keeps its sessions in
    memory, so their call counters start again from zero here: a closing receipt after it counts
    only the calls after it. `recovered`: calls it signed on this start as of unknown outcome."""

    kind: Literal["start"]
    recovered: int = Field(default=0, ge=0)
    context: CallContext = CallContext()  # names no execution or trace; never sent


class ReconcileReceipt(_Chained):
    """What became of a call whose answer the gateway never saw, or whose tool only accepted it
    (`upstream.unknown`), as the system of record told the gateway afterwards. `reconciles` is that
    call's receipt id; `context` and `tool` are copied from it, so the platform finds it with the
    trace. `no_longer`: the work had been done, and at a second look the record did not show it any more
    (ADR-0064). It does not take back what was said of the call: that was true then. `half_done`: beside
    `not_committed`, the change is in the record that the tool writes, or where that was not read, the tool's
    own answer had said that it was made. The two do not agree now, and a person has to put that right
    (ADR-0066)."""

    kind: Literal["reconcile"]
    context: CallContext
    tool: Annotated[str, Field(min_length=1, max_length=128)]
    reconciles: UUID
    outcome: Literal["committed", "not_committed", "no_longer"]
    half_done: bool = False  # only written down when it is so: an older platform does not know the word
    lookup: Lookup
    first_record: FirstRecord | None = None  # only when it was read, for the same reason


class ToolWay(_Strict):
    """What a try found on the way to a tool around the gateway. `network`: whether its upstream can be
    connected to from the agent's place. `token`: whether the upstream refuses a call without the gateway's
    token, and takes one that has it."""

    network: Literal["closed", "open", "unknown"]
    token: Literal["refused", "not_refused", "unknown"]

    @property
    def closed(self) -> bool:
        return self.network == "closed" or self.token == "refused"  # noqa: S105 - a result, not a secret

    @property
    def open(self) -> bool:
        """The try found a way. Neither `closed` nor `open`: it could not tell."""
        return not self.closed and (self.network == "open" or self.token == "not_refused")  # noqa: S105


class BoundaryResult(_Strict):
    """Whether the agent can go around the gateway (ADR-0045), as it was tried `at` that time."""

    at: AwareDatetime
    tools: Annotated[
        dict[Annotated[str, Field(min_length=1, max_length=128)], ToolWay],
        Field(min_length=1, max_length=300),
    ]
    # other addresses the operator says the agent must not reach
    addresses: Annotated[dict[Short, Literal["closed", "open", "unknown"]], Field(max_length=50)] = {}

    @property
    def ways(self) -> dict[str, Any]:
        """What the agent can reach around the gateway: the tools, and the other addresses."""
        return {
            "tools": {t: w.model_dump() for t, w in sorted(self.tools.items()) if w.open},
            "addresses": sorted(a for a, found in self.addresses.items() if found == "open"),
        }

    @property
    def closed_tools(self) -> set[str]:
        """The tools with no way around the gateway. None while another address is open: whatever answers
        there can do what a tool does."""
        if "open" in self.addresses.values():
            return set()
        return {t for t, w in self.tools.items() if w.closed}


class StopHeld(_Strict):
    """The stop of the agent that the gateway holds (ADR-0056)."""

    stop_id: UUID
    under_way: int = Field(ge=0)  # calls that had left, and whose receipt was not signed yet
    open: int = Field(ge=0)  # calls whose outcome is still being looked up


_Amount = Annotated[str, Field(pattern=r"^[0-9]{1,40}(\.[0-9]{1,40})?$")]


class TotalHeld(_Strict):
    """A total of the policy, as the gateway counts it."""

    name: Annotated[str, Field(min_length=1, max_length=64)]
    max: _Amount
    per: Literal["hour", "day", "week"]
    each: Annotated[str, Field(max_length=64)] | None  # one for each of these; then `used` says nothing
    used: _Amount | None  # None also when it could not be read
    stopped: int = Field(ge=0)  # calls this process refused for it within the period


_ToolNames = Annotated[list[Short], Field(max_length=200)]  # a guardrail policy has no more tools


class WorkNotShown(_Strict):
    """The tools for which every good answer counts as done work, also an empty one: nothing says what shows
    it (ADR-0065)."""

    tools: _ToolNames  # they change something, and have neither `answer` nor a record that decides
    # they have neither, too, and the policy does not say whether they change something: MCP tools without
    # `labels`. Of a route its method says it
    not_labelled: _ToolNames
    # another record decides about their work, and nobody has said which one they write themselves: whether a
    # call that was not done is half done is only their own word then (ADR-0067). None: an older gateway
    first_not_said: _ToolNames | None = None


class NoRule(_Strict):
    """The tools that change something and that the agent may call as it likes: they have no rule about what
    a call does or how often it is made, and no approval (ADR-0071)."""

    tools: _ToolNames
    # MCP tools that have no such rule either, and of which the policy does not say whether they change
    # something. Their server does not say that they do
    not_labelled: _ToolNames
    # by the policy's `labels` they change nothing, and by their MCP server they do. Here also with a rule:
    # whatever goes by the label is wrong for them
    said_to_read: _ToolNames


MOST_LACKING = 1000


class Lacks(_Strict):
    tool: Short
    arg: Annotated[str, Field(min_length=1, max_length=200)]
    rules: Annotated[list[Literal["tenant", "ownership"]], Field(min_length=1, max_length=2)]


MOST_PLACES = 20


class NotClosed(_Strict):
    """A tool that touches an object, and where a call of it may have a name that the policy does not know."""

    tool: Short
    # "" for the call itself, `items.*` for something inside it. The first ones, if there are more
    places: Annotated[
        list[Annotated[str, Field(max_length=200)]], Field(min_length=1, max_length=MOST_PLACES)
    ]


class ToldByLess(_Strict):
    """An object of the policy, and arguments that may say which one is meant and that it knows nothing of."""

    object: Annotated[str, Field(min_length=1, max_length=64)]
    beside: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=200)]], Field(min_length=1, max_length=MOST_PLACES)
    ]
    tools: _ToolNames


class TouchesNothing(_Strict):
    """A tool that by the policy names no object. `why`: what the policy says about it. Left out if it
    says nothing."""

    tool: Short
    why: Annotated[str, Field(min_length=1, max_length=200)] | None = None


class NobodyAsks(_Strict):
    """The tools that take an argument by which other tools are asked whose record it is, and that are not
    asked themselves (ADR-0073)."""

    lacking: Annotated[list[Lacks], Field(max_length=MOST_LACKING)]
    # nobody has said yet which arguments these take
    not_known: _ToolNames
    # None: a gateway from before it, which does not say
    not_closed: Annotated[list[NotClosed], Field(max_length=200)] | None = None
    # Left out when there are none: a platform from before it refuses the field
    told_by_less: Annotated[list[ToldByLess], Field(max_length=50)] | None = None
    touches_nothing: Annotated[list[TouchesNothing], Field(max_length=200)] | None = (
        None  # the same goes for it
    )


class Checkpoint(_Strict):
    """The chain's tip at a moment, signed even when there was no traffic."""

    v: Literal[1]
    gateway_id: GatewayId
    key_id: KeyId
    seq: int = Field(ge=0)
    digest: Digest | None
    at: AwareDatetime
    # MCP tools their server no longer describes as pinned, and in which parts (ADR-0039). Left out when
    # there are none: a platform from before it refuses the field
    tools_changed: (
        Annotated[
            dict[
                Annotated[str, Field(min_length=1, max_length=64)],
                Annotated[list[Short], Field(max_length=20)],
            ],
            Field(max_length=200),
        ]
        | None
    ) = None
    # the folder this gateway shares its sessions in, by an id that is written in it (ADR-0041). Left out
    # when it shares with nobody
    sessions_in: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")] | None = None
    # in the checkpoint after a try, and left out of the others
    boundary: BoundaryResult | None = None
    # while its agent is stopped, and left out otherwise
    stopped: StopHeld | None = None
    # the totals of its policy, and left out when it has none (ADR-0059)
    totals: Annotated[list[TotalHeld], Field(max_length=50)] | None = None
    # in every checkpoint, with empty lists too: left out means a gateway from before it, which does not
    # say. A platform from before it refuses the field, so the platform is updated first
    work_not_shown: WorkNotShown | None = None
    no_rule: NoRule | None = None  # the same goes for it
    nobody_asks: NobodyAsks | None = None  # and for this one

    def model_post_init(self, _: Any) -> None:
        if (self.seq == 0) != (self.digest is None):
            raise ValueError("digest is empty exactly for an empty chain (seq 0)")


Receipt = Annotated[CallReceipt | CloseReceipt | ReconcileReceipt | StartReceipt, Field(discriminator="kind")]
_RECEIPT = TypeAdapter(Receipt)


def validate_payload(
    payload_type: str, payload: Any
) -> CallReceipt | CloseReceipt | ReconcileReceipt | StartReceipt | Checkpoint:
    try:
        if payload_type == RECEIPT_TYPE:
            return _RECEIPT.validate_python(payload)
        if payload_type == CHECKPOINT_TYPE:
            return Checkpoint.model_validate(payload)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first["loc"]) or "payload"
        raise ReceiptError("invalid_payload", f"{where}: {first['msg']}") from exc
    raise ReceiptError("unsupported_type", f"unsupported payload type '{payload_type}'")


# ------------------------------------------------------------------ keys and DSSE


def private_key_from_seed(seed: bytes) -> Ed25519PrivateKey:
    return Ed25519PrivateKey.from_private_bytes(seed)


def public_key_b64(key: Signer | Ed25519PublicKey) -> str:
    pub = key if isinstance(key, Ed25519PublicKey) else key.public_key()
    return base64.b64encode(pub.public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()


def _b64decode(text: Any, what: str, code: str) -> bytes:
    if not isinstance(text, str):
        raise ReceiptError(code, f"{what} must be base64 text")
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ReceiptError(code, f"{what} is not base64") from exc


def load_public_key(text: str) -> Ed25519PublicKey:
    raw = _b64decode(text, "public key", "invalid_key")
    if len(raw) != 32:
        raise ReceiptError("invalid_key", "an Ed25519 public key is 32 bytes")
    return Ed25519PublicKey.from_public_bytes(raw)


ATTESTATION_STATES = ("verified", "bad_signature", "unknown_key", "malformed")


def attestation_message(receipt_id: Any, result_digest: str) -> bytes:
    """What an upstream signs (ADR-0021 §2): the receipt id the gateway sent with the call
    (`X-Agentrel-Receipt-Id`) and the digest of its answer, as RFC 8785 JSON. The receipt id
    binds the signature to one call: it does not verify on another receipt with the same
    answer."""
    return jcs({"receipt_id": str(receipt_id), "result_digest": result_digest})


def verify_attestation(
    attestation: Mapping[str, Any] | None,
    result_digest: str | None,
    keys: Mapping[str, Ed25519PublicKey],
    receipt_id: Any,
) -> str | None:
    """An upstream's signature over what it did: Ed25519 over `attestation_message`. None when
    there is no attestation; otherwise one of ATTESTATION_STATES. `keys` are the upstream keys
    registered for the receipt's tool."""
    if not attestation:
        return None
    key_id, sig = attestation.get("key_id"), attestation.get("sig")
    if not isinstance(key_id, str) or not isinstance(sig, str) or not result_digest or not receipt_id:
        return "malformed"
    key = keys.get(key_id)
    if key is None:
        return "unknown_key"
    try:
        key.verify(
            _b64decode(sig, "attestation signature", "malformed"),
            attestation_message(receipt_id, result_digest),
        )
    except ReceiptError:
        return "malformed"
    except InvalidSignature:
        return "bad_signature"
    return "verified"


def pae(payload_type: str, payload: bytes) -> bytes:
    """DSSE pre-authentication encoding: what is actually signed."""
    t = payload_type.encode()
    return b"DSSEv1 %d %s %d %s" % (len(t), t, len(payload), payload)


def _digest_of(payload_type: str, payload: bytes) -> str:
    return "sha256:" + hashlib.sha256(pae(payload_type, payload)).hexdigest()


def envelope_digest(envelope: Mapping[str, Any]) -> str:
    """The chain links envelopes by this: the signed bytes, not the envelope's JSON spelling."""
    return _digest_of(envelope["payloadType"], _b64decode(envelope["payload"], "payload", "invalid_envelope"))


def sign(payload_type: str, payload: bytes, key_id: str, key: Signer) -> dict[str, Any]:
    sig = key.sign(pae(payload_type, payload))
    return {
        "payloadType": payload_type,
        "payload": base64.b64encode(payload).decode(),
        "signatures": [{"keyid": key_id, "sig": base64.b64encode(sig).decode()}],
    }


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"duplicate key '{k}'")
        out[k] = v
    return out


def _no_constants(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


@dataclass(frozen=True)
class Opened:
    payload_type: str
    payload: dict[str, Any]
    model: CallReceipt | CloseReceipt | ReconcileReceipt | StartReceipt | Checkpoint
    key_id: str
    digest: str
    raw: bytes = field(repr=False)


def open_envelope(envelope: Any, keys: Mapping[str, Ed25519PublicKey]) -> Opened:
    """Verifies the signature with the key the envelope names, then parses and checks the payload.
    Raises ReceiptError; returns nothing that was not signed."""
    if not isinstance(envelope, dict) or set(envelope) != {"payloadType", "payload", "signatures"}:
        raise ReceiptError("invalid_envelope", "an envelope has payloadType, payload and signatures only")
    ptype = envelope["payloadType"]
    if ptype not in PAYLOAD_TYPES:
        raise ReceiptError("unsupported_type", f"unsupported payload type '{ptype}'")
    sigs = envelope["signatures"]
    if not isinstance(sigs, list) or len(sigs) != 1 or not isinstance(sigs[0], dict):
        raise ReceiptError("invalid_envelope", "exactly one signature is expected")
    if set(sigs[0]) != {"keyid", "sig"} or not isinstance(sigs[0]["keyid"], str):
        raise ReceiptError("invalid_envelope", "a signature has keyid and sig only")
    payload = _b64decode(envelope["payload"], "payload", "invalid_envelope")
    if len(payload) > MAX_PAYLOAD_BYTES:
        raise ReceiptError("invalid_envelope", f"payload over {MAX_PAYLOAD_BYTES} bytes")
    sig = _b64decode(sigs[0]["sig"], "signature", "invalid_envelope")
    key_id = sigs[0]["keyid"]
    key = keys.get(key_id)
    if key is None:
        raise ReceiptError("unknown_key", f"no usable key '{key_id}'")
    try:
        key.verify(sig, pae(ptype, payload))
    except InvalidSignature as exc:
        raise ReceiptError("bad_signature", f"signature does not verify with key '{key_id}'") from exc
    try:
        data = json.loads(payload, object_pairs_hook=_no_duplicates, parse_constant=_no_constants)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ReceiptError("invalid_payload", f"payload is not strict JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ReceiptError("invalid_payload", "payload must be a JSON object")
    model = validate_payload(ptype, data)
    if model.key_id != key_id:
        raise ReceiptError("key_mismatch", f"signed with '{key_id}' but names '{model.key_id}'")
    return Opened(ptype, data, model, key_id, _digest_of(ptype, payload), payload)


# ------------------------------------------------------------------ the gateway's side


def _iso(at: datetime) -> str:
    if at.tzinfo is None:
        raise ReceiptError("invalid_payload", "receipt times need a time zone")
    return at.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _serialize(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


class ReceiptChain:
    """Signs a gateway's receipts in order. Persist `seq` and `prev` with each receipt (the
    spool) and pass them back after a restart, or the chain forks."""

    def __init__(
        self,
        gateway_id: str,
        key_id: str,
        key: Signer,
        *,
        seq: int = 0,
        prev: str | None = None,
    ):
        self.gateway_id, self.key_id, self.key = gateway_id, key_id, key
        self.seq, self.prev = seq, prev

    def rotate(self, key_id: str, key: Signer) -> None:
        self.key_id, self.key = key_id, key

    def _append(self, body: dict[str, Any], at: datetime | None, receipt_id: UUID | None) -> dict[str, Any]:
        payload = {
            "v": 1,
            "receipt_id": str(receipt_id or uuid4()),
            "gateway_id": self.gateway_id,
            "key_id": self.key_id,
            "seq": self.seq + 1,
            "prev": self.prev,
            "at": _iso(at or datetime.now(UTC)),
            **body,
        }
        validate_payload(RECEIPT_TYPE, payload)  # nothing invalid is signed or counted
        raw = _serialize(payload)
        envelope = sign(RECEIPT_TYPE, raw, self.key_id, self.key)
        self.seq, self.prev = payload["seq"], _digest_of(RECEIPT_TYPE, raw)
        return envelope

    def call(
        self, body: dict[str, Any], *, at: datetime | None = None, receipt_id: UUID | None = None
    ) -> dict[str, Any]:
        return self._append({"kind": "call", **body}, at, receipt_id)

    def close(
        self,
        context: dict[str, Any],
        *,
        calls: int,
        last_seq: int | None = None,
        at: datetime | None = None,
        receipt_id: UUID | None = None,
        reason: str | None = None,
    ) -> dict[str, Any]:
        last = last_seq if last_seq is not None else (self.seq if calls and self.seq else None)
        body: dict[str, Any] = {"kind": "close", "context": context, "calls": calls, "last_seq": last}
        if reason is not None:
            body["reason"] = reason
        return self._append(body, at, receipt_id)

    def start(
        self, *, recovered: int = 0, at: datetime | None = None, receipt_id: UUID | None = None
    ) -> dict[str, Any]:
        return self._append({"kind": "start", "recovered": recovered}, at, receipt_id)

    def reconcile(
        self, body: dict[str, Any], *, at: datetime | None = None, receipt_id: UUID | None = None
    ) -> dict[str, Any]:
        return self._append({"kind": "reconcile", **body}, at, receipt_id)

    def checkpoint(
        self,
        *,
        at: datetime | None = None,
        tools_changed: dict[str, list[str]] | None = None,
        sessions_in: str | None = None,
        boundary: dict[str, Any] | None = None,
        stopped: dict[str, Any] | None = None,
        totals: list[dict[str, Any]] | None = None,
        work_not_shown: dict[str, list[str]] | None = None,
        no_rule: dict[str, list[str]] | None = None,
        nobody_asks: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "v": 1,
            "gateway_id": self.gateway_id,
            "key_id": self.key_id,
            "seq": self.seq,
            "digest": self.prev,
            "at": _iso(at or datetime.now(UTC)),
        }
        if tools_changed:
            payload["tools_changed"] = tools_changed
        if sessions_in:
            payload["sessions_in"] = sessions_in
        if boundary:
            payload["boundary"] = {"at": _iso(datetime.now(UTC)), **boundary}
        if stopped:
            payload["stopped"] = stopped
        if totals:
            payload["totals"] = totals
        if work_not_shown is not None:
            payload["work_not_shown"] = work_not_shown
        if no_rule is not None:
            payload["no_rule"] = no_rule
        if nobody_asks is not None:
            payload["nobody_asks"] = nobody_asks
        validate_payload(CHECKPOINT_TYPE, payload)
        return sign(CHECKPOINT_TYPE, _serialize(payload), self.key_id, self.key)
