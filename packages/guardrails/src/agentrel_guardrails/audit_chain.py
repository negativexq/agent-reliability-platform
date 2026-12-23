"""The audit log's hash chain (ADR-0033): the format, and the check anyone can run.

Every entry has a number and a hash over the hash before it and its own text, so an entry that was
changed, removed or put in later no longer fits. Someone who controls the database could compute the
whole chain again. A checkpoint stops that: the hash at one number, signed with a key the database does
not hold. Keep one somewhere else, and also a log that was cut off after it is noticed.
"""

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from agentrel_guardrails.attestation import UnknownKey, open_signed
from agentrel_guardrails.receipts import sign
from agentrel_guardrails.vault import Signer

CHECKPOINT_TYPE = "application/vnd.agentrel.audit-checkpoint+json"
GENESIS = "0" * 64
MAX_LISTED = 50


def link(previous: str, payload: str) -> str:
    return hashlib.sha256(f"{previous}\n{payload}".encode()).hexdigest()


def sign_checkpoint(
    workspace: str, seq: int, digest: str, at: str, key_id: str, key: Signer
) -> dict[str, Any]:
    doc = {"v": 1, "workspace": workspace, "seq": seq, "hash": digest, "at": at}
    return sign(CHECKPOINT_TYPE, json.dumps(doc, sort_keys=True, separators=(",", ":")).encode(), key_id, key)


@dataclass(frozen=True)
class Entry:
    seq: int
    hash: str
    payload: str | None  # None: the chain has the number, the entry itself is gone


@dataclass
class Result:
    entries: int = 0
    head: str = GENESIS
    signed_seq: int = 0  # up to here a trusted checkpoint vouches for the log
    signed_at: str | None = None
    problems: list[dict[str, Any]] = field(default_factory=list)
    problem_count: int = 0
    unknown_keys: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        """`broken`: the log is not what was written. `incomplete`: nothing contradicts it, but a
        checkpoint could not be checked. `empty`: there is nothing to check, and a log that was
        deleted whole looks the same. `intact`: none of these."""
        if self.problem_count:
            return "broken"
        return "incomplete" if self.unknown_keys else "intact" if self.entries else "empty"

    def add(self, seq: int, kind: str, message: str) -> None:
        self.problem_count += 1
        if len(self.problems) < MAX_LISTED:
            self.problems.append({"seq": seq, "kind": kind, "message": message})


def verify(
    entries: Iterable[Entry],
    checkpoints: Sequence[Any],
    keys: Mapping[str, Ed25519PublicKey],
    workspace: str,
) -> Result:
    """Checks a workspace's whole chain, entries in the order of their numbers."""
    r = Result()
    signed: dict[int, list[dict[str, Any]]] = {}
    for envelope in checkpoints:
        try:
            doc, _ = open_signed(envelope, keys, CHECKPOINT_TYPE)
            if doc.get("workspace") != workspace:
                raise ValueError("it is about another workspace")
            if not isinstance(doc.get("seq"), int) or not isinstance(doc.get("hash"), str):
                raise ValueError("it names no entry")
        except UnknownKey:
            key_id = str(envelope["signatures"][0]["keyid"])
            if key_id not in r.unknown_keys:
                r.unknown_keys.append(key_id)
            continue
        except ValueError as exc:
            r.add(0, "bad_checkpoint", f"a checkpoint cannot be used: {exc}")
            continue
        signed.setdefault(doc["seq"], []).append(doc)

    previous: str | None = GENESIS
    last = 0
    for e in entries:
        r.entries += 1
        if e.seq != last + 1:
            gone = f"entry {last + 1} is" if e.seq == last + 2 else f"entries {last + 1} to {e.seq - 1} are"
            r.add(last + 1, "missing", f"{gone} missing from the chain")
            previous = None  # nothing to check this entry against
        if e.payload is None:
            r.add(e.seq, "missing", f"entry {e.seq} was removed")
        elif previous is not None and link(previous, e.payload) != e.hash:
            r.add(e.seq, "changed", f"entry {e.seq} is not what was written")
        for doc in signed.pop(e.seq, []):
            if doc["hash"] != e.hash:
                r.add(e.seq, "rewritten", f"the log up to entry {e.seq} is not the one that was signed")
            else:
                r.signed_seq, r.signed_at = e.seq, doc.get("at")
        previous, last = e.hash, e.seq
    r.head = previous or GENESIS
    for seq in sorted(signed):
        r.add(seq, "cut_off", f"a signed checkpoint covers {seq} entries, the log has only {last}")
    return r
