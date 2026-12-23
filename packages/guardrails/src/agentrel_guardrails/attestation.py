"""Signed release attestations (ADR-0025): a release decision as an in-toto Statement v1 in a DSSE
envelope, signed with Ed25519 by the same code that signs tool receipts (ADR-0021).

The platform signs (`sign_statement`); anyone holding the public key verifies (`verify`), with no
platform dependency and no call to the platform.
"""

import base64
import binascii
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from agentrel_guardrails.receipts import ReceiptError, load_public_key, pae, sign
from agentrel_guardrails.vault import Signer

PAYLOAD_TYPE = "application/vnd.in-toto+json"
STATEMENT_TYPE = "https://in-toto.io/Statement/v1"
PREDICATE_TYPE = "https://github.com/negativexq/agent-reliability-platform/blob/main/docs/attestations/release-decision-v1.md"
MAX_PAYLOAD_BYTES = 256 * 1024
WITHDRAWALS_TYPE = "application/vnd.agentrel.withdrawals+json"
MAX_WITHDRAWALS_BYTES = 8 * 1024 * 1024
WITHDRAWALS_MAX_AGE = timedelta(days=7)
CLOCK_SKEW = timedelta(minutes=5)


def _serialize(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def behavior_digest(artifact_digest: str, behavior: Mapping[str, Any]) -> str:
    """The behavioral fingerprint (ADR-0024), as the platform computes it: the image and the
    settings declared as behavior, as canonical JSON."""
    doc = {"artifact": artifact_digest, "behavior": {k: behavior[k] for k in sorted(behavior)}}
    return "sha256:" + hashlib.sha256(_serialize(doc)).hexdigest()


def subject_digest(artifact_digest: str) -> dict[str, str]:
    """`sha256:abc…` → `{"sha256": "abc…"}`, the in-toto digest set."""
    algo, sep, value = artifact_digest.partition(":")
    if not sep or not algo or not value:
        raise ValueError(f"artifact digest '{artifact_digest}' is not <algorithm>:<hex>")
    return {algo: value}


def statement(subject_name: str, artifact_digest: str, predicate: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "_type": STATEMENT_TYPE,
        "subject": [{"name": subject_name, "digest": subject_digest(artifact_digest)}],
        "predicateType": PREDICATE_TYPE,
        "predicate": dict(predicate),
    }


def sign_statement(stmt: Mapping[str, Any], key_id: str, key: Signer) -> dict[str, Any]:
    return sign(PAYLOAD_TYPE, _serialize(stmt), key_id, key)


def envelope_digest(envelope: Mapping[str, Any]) -> str:
    """The digest of what was signed (the DSSE pre-authentication encoding of the payload)."""
    payload = base64.b64decode(envelope["payload"], validate=True)
    return "sha256:" + hashlib.sha256(pae(envelope["payloadType"], payload)).hexdigest()


def private_key(seed_b64: str) -> Ed25519PrivateKey:
    try:
        seed = base64.b64decode(seed_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("the attestation key is not base64") from exc
    if len(seed) != 32:
        raise ValueError("the attestation key is a 32-byte Ed25519 seed, base64")
    return Ed25519PrivateKey.from_private_bytes(seed)


def parse_keys(text: str) -> dict[str, Ed25519PublicKey]:
    """`id=public key,id2=public key` (base64 raw Ed25519 public keys)."""
    out: dict[str, Ed25519PublicKey] = {}
    for part in (p.strip() for p in text.split(",")):
        if not part:
            continue
        key_id, sep, pub = part.partition("=")
        if not sep or not key_id.strip() or not pub.strip():
            raise ValueError(f"'{part}' is not id=public key")
        try:
            out[key_id.strip()] = load_public_key(pub.strip())
        except ReceiptError as exc:
            raise ValueError(f"key '{key_id.strip()}': {exc}") from exc
    return out


@dataclass
class Verification:
    ok: bool
    problems: list[str] = field(default_factory=list)
    statement: dict[str, Any] | None = None
    key_id: str | None = None
    # what a pass means: "deployment" (this artifact, with this behavior, may run) or "signature"
    # (the platform signed this decision; nothing was compared)
    scope: str = "deployment"

    @property
    def predicate(self) -> dict[str, Any]:
        return (self.statement or {}).get("predicate") or {}


class UnknownKey(ValueError):
    pass


def open_signed(
    envelope: Any,
    keys: Mapping[str, Ed25519PublicKey],
    payload_type: str = PAYLOAD_TYPE,
    max_bytes: int = MAX_PAYLOAD_BYTES,
) -> tuple[dict[str, Any], str]:
    """The signed document and the id of the key that signed it, or ValueError saying what is wrong."""
    if not isinstance(envelope, dict) or set(envelope) != {"payloadType", "payload", "signatures"}:
        raise ValueError("not a DSSE envelope: payloadType, payload and signatures expected")
    if envelope["payloadType"] != payload_type:
        raise ValueError(f"payload type is '{envelope['payloadType']}', not {payload_type}")
    sigs = envelope["signatures"]
    if not isinstance(sigs, list) or len(sigs) != 1 or not isinstance(sigs[0], dict):
        raise ValueError("exactly one signature is expected")
    key_id, sig_b64 = sigs[0].get("keyid"), sigs[0].get("sig")
    if not isinstance(key_id, str) or not isinstance(sig_b64, str):
        raise ValueError("a signature has a keyid and a sig")
    key = keys.get(key_id)
    if key is None:
        raise UnknownKey(f"signed with key '{key_id}', which is not one you trust")
    try:
        payload = base64.b64decode(envelope["payload"], validate=True)
        sig = base64.b64decode(sig_b64, validate=True)
    except (binascii.Error, ValueError, TypeError) as exc:
        raise ValueError("payload or signature is not base64") from exc
    if len(payload) > max_bytes:
        raise ValueError(f"payload over {max_bytes} bytes")
    try:
        key.verify(sig, pae(payload_type, payload))
    except InvalidSignature as exc:
        raise ValueError(
            f"the signature does not verify with key '{key_id}': the file was changed or forged"
        ) from exc
    data = json.loads(payload)
    if not isinstance(data, dict):
        raise ValueError("the statement is not a JSON object")
    return data, key_id


def sign_withdrawals(doc: Mapping[str, Any], key_id: str, key: Signer) -> dict[str, Any]:
    return sign(WITHDRAWALS_TYPE, _serialize(doc), key_id, key)


def _time(value: Any) -> datetime:
    t = datetime.fromisoformat(value)
    if t.tzinfo is None:
        raise ValueError(f"'{value}' has no time zone")
    return t


def withdrawn(
    stmt: Mapping[str, Any],
    envelope: Any,
    keys: Mapping[str, Ed25519PublicKey],
    *,
    max_age: timedelta = WITHDRAWALS_MAX_AGE,
    now: datetime | None = None,
) -> str | None:
    """Why a signed decision does not count any more, by a signed list of withdrawn artifacts (ADR-0037), or
    None. A list that cannot answer (another workspace's, too old, older than the decision) is a reason
    too: not knowing whether it was withdrawn is not the same as knowing that it was not."""
    now = now or datetime.now(UTC)
    pred = stmt.get("predicate") or {}
    try:
        doc, _ = open_signed(envelope, keys, WITHDRAWALS_TYPE, MAX_WITHDRAWALS_BYTES)
        if doc.get("version") != 1:
            return f"the list of withdrawals has version {doc.get('version')}, which this program cannot read"
        for ours, theirs in (("workspace", pred.get("workspace")), ("issuer", pred["verifier"]["id"])):
            if doc[ours] != theirs:
                return f"the list of withdrawals is for {ours} '{doc[ours]}', the decision is from '{theirs}'"
        issued, decided = _time(doc["issuedAt"]), _time(pred["decidedAt"])
        entries = [
            (e["artifact"], subject_digest(e["artifact"]), e["id"], _time(e["at"])) for e in doc["withdrawn"]
        ]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return f"the list of withdrawals cannot be read: {exc!s}"
    if issued > now + CLOCK_SKEW:
        return f"the list of withdrawals was issued in the future ({issued.isoformat()})"
    if now - issued > max_age:
        return f"the list of withdrawals is from {issued:%Y-%m-%d %H:%M}, older than {max_age.days} days"
    if issued < decided:
        return "the list of withdrawals is older than the decision: fetch a new one"
    knows = (pred.get("withdrawal") or {}).get("id")
    digests = [s.get("digest") for s in stmt.get("subject") or []]
    for artifact, digest, wid, at in entries:
        if digest in digests and wid != knows:
            return f"withdrawn on {at:%Y-%m-%d}: the platform took back what it had decided about {artifact}"
    return None


def verify(
    envelope: Any,
    keys: Mapping[str, Ed25519PublicKey],
    *,
    artifact_digest: str | None = None,
    behavior_digest: str | None = None,
    require_pass: bool = True,
    signature_only: bool = False,
    withdrawals: Any = None,
    ignore_withdrawals: bool = False,
    withdrawals_max_age: timedelta = WITHDRAWALS_MAX_AGE,
) -> Verification:
    """Checks an attestation as ADR-0025 says: signature, statement type, a PASS decision, the
    artifact about to run, and the behavior it runs with (the `behavior_tested` rule of
    ADR-0024: the evidence ran with exactly this fingerprint and every run shows one).

    A signature alone says the platform made this decision about *some* artifact, not that the
    one about to run is it. So the artifact is required, and so is the behavior when the
    evidence ran with declared behavior: a check that leaves one out is refused rather than
    passed. The same holds for whether it was withdrawn since (ADR-0037): give a recent `withdrawals`
    list, or say with `ignore_withdrawals` that you do not ask. `signature_only`
    asks only who signed what (an audit of a file, not a deployment gate), and says so in
    `Verification.scope`."""
    try:
        stmt, key_id = open_signed(envelope, keys)
    except ValueError as exc:
        return Verification(False, [str(exc)])
    v = Verification(True, [], stmt, key_id, scope="signature" if signature_only else "deployment")
    if stmt.get("_type") != STATEMENT_TYPE or stmt.get("predicateType") != PREDICATE_TYPE:
        v.problems.append("not a release decision statement")
    pred = v.predicate
    if require_pass and pred.get("decision") != "PASS":
        v.problems.append(
            f"the decision is {pred.get('decision')}, not PASS: {pred.get('reason', '')}".rstrip(": ")
        )
    if artifact_digest is not None:
        want = subject_digest(artifact_digest)
        if not any(s.get("digest") == want for s in stmt.get("subject") or []):
            got = ", ".join(
                ":".join(next(iter((s.get("digest") or {"?": "?"}).items())))
                for s in stmt.get("subject") or []
            )
            v.problems.append(f"the decision is about {got or 'no artifact'}, not {artifact_digest}")
    beh = pred.get("behavior") or {}
    evaluated = beh.get("evaluated") or {}
    if not signature_only:
        if artifact_digest is None:
            v.problems.append(
                "no artifact to compare: give the digest of the artifact about to run "
                "(a signature alone does not say it is this one)"
            )
        if behavior_digest is None and evaluated:
            v.problems.append(
                f"no behavior to compare: the evidence ran with {', '.join(sorted(evaluated))}; "
                "give the fingerprint the artifact runs with"
            )
    if withdrawals is not None:
        if why := withdrawn(stmt, withdrawals, keys, max_age=withdrawals_max_age):
            v.problems.append(why)
    elif not signature_only and not ignore_withdrawals:
        v.problems.append(
            "no list of withdrawals to compare: the platform may have taken this decision back since "
            "(`agentrel attestation withdrawals` fetches one)"
        )
    if behavior_digest is not None:
        without = beh.get("runsWithout") or 0
        if behavior_digest not in evaluated:
            v.problems.append(
                f"the evidence did not run with behavior {behavior_digest}"
                + (
                    f" (it ran with {', '.join(sorted(evaluated))})"
                    if evaluated
                    else " (it shows no behavior)"
                )
            )
        elif len(evaluated) > 1:
            v.problems.append(
                f"the evidence ran with {len(evaluated)} behavioral fingerprints, not only this one"
            )
        if without:
            v.problems.append(
                f"{without} evaluation runs do not show which behavioral settings they ran with"
            )
    v.ok = not v.problems
    return v
