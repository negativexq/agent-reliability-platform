"""Signing release decisions (ADR-0025). The format and the verification live in
`agentrel_guardrails.attestation`, which the CLI uses too."""

from functools import lru_cache
from typing import Any

from agentrel_guardrails import attestation as fmt
from agentrel_guardrails.receipts import public_key_b64
from agentrel_guardrails.vault import Signer, VaultSigner
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agentrel_api.core.config import get_settings
from agentrel_api.core.errors import ValidationFailed

API_VERSION = "0.1.0"


@lru_cache
def _signing_key(seed: str) -> Ed25519PrivateKey:
    return fmt.private_key(seed)


@lru_cache
def _vault_key(
    url: str,
    key: str,
    version: int,
    mount: str,
    namespace: str | None,
    token: str | None,
    file: str | None,
    ca: str | None,
) -> VaultSigner:
    return VaultSigner(
        url,
        key,
        key_version=version,
        mount=mount,
        namespace=namespace,
        token=token,
        token_file=file,
        ca_file=ca,
    )


def signer() -> tuple[str, Signer] | None:
    """The key that signs new decisions, or None when the platform has none. Raises SignerUnavailable
    (answered as 503) when it is in a vault that cannot be asked."""
    s = get_settings()
    if s.attestation_vault_url:
        if s.attestation_key:
            raise ValidationFailed("set AGENTREL_ATTESTATION_KEY or AGENTREL_ATTESTATION_VAULT_URL, not both")
        try:
            return s.attestation_key_id, _vault_key(
                s.attestation_vault_url,
                s.attestation_vault_key,
                s.attestation_vault_key_version,
                s.attestation_vault_mount,
                s.attestation_vault_namespace,
                s.attestation_vault_token or None,
                s.attestation_vault_token_file or None,
                s.attestation_vault_ca_file or None,
            )
        except ValueError as exc:
            raise ValidationFailed(f"AGENTREL_ATTESTATION_VAULT_*: {exc}") from exc
    if not s.attestation_key:
        return None
    try:
        return s.attestation_key_id, _signing_key(s.attestation_key)
    except ValueError as exc:  # a misconfigured key must not silently stop signing
        raise ValidationFailed(f"AGENTREL_ATTESTATION_KEY: {exc}") from exc


def configured() -> bool:
    """Whether there is a key to sign with, without asking for it."""
    s = get_settings()
    return bool(s.attestation_key or s.attestation_vault_url)


def keys() -> list[dict[str, Any]]:
    """The public keys attestations verify with: the current one and those that signed before."""
    s = get_settings()
    out: list[dict[str, Any]] = []
    current = signer()
    if current:
        out.append(
            {
                "key_id": current[0],
                "algorithm": "ed25519",
                "public_key": public_key_b64(current[1]),
                "retired": False,
            }
        )
    for key_id, pub in fmt.parse_keys(s.attestation_retired_keys).items():
        if current and key_id == current[0]:
            continue
        out.append(
            {"key_id": key_id, "algorithm": "ed25519", "public_key": public_key_b64(pub), "retired": True}
        )
    return out


def behavior_evaluated(evidence: dict[str, Any]) -> tuple[dict[str, dict[str, str]], int]:
    """The behavioral fingerprints an evidence document's runs executed with (ADR-0024), with
    their settings, and how many runs show none."""
    out: dict[str, dict[str, str]] = {}
    without = 0
    for r in evidence.get("evaluation_runs") or []:
        pv = r.get("provenance") or {}
        if pv.get("behavior_digest"):
            out[pv["behavior_digest"]] = pv.get("behavior") or {}
        else:
            without += 1
    return out, without


def tests_read(evidence: dict[str, Any]) -> dict[str, int]:
    """How many of the runs tested what a reviewer had read when this was decided (ADR-0036)."""
    runs = evidence.get("evaluation_runs") or []
    read = 0
    for r in runs:
        parts = [
            r[k]
            for k, asked in (("suite", "suite_id"), ("dataset_version", "dataset_version"))
            if r.get(asked)
        ]
        as_written = not r.get("faults") and not (r.get("suite") or {}).get("repeated_less")
        read += bool(parts) and as_written and all((p or {}).get("approval") for p in parts)
    judges = evidence.get("judges") or []
    return {
        "runs": len(runs),
        "approved": read,
        **(
            {"judges": len(judges), "judgesApproved": sum(1 for j in judges if j.get("approval"))}
            if judges
            else {}
        ),
    }


def sign_decision(
    *,
    decision_id: str,
    workspace: str,
    evidence: dict[str, Any],
    evidence_digest: str,
    rule_results: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """The decision as a signed in-toto statement, or None without a key. Built from the
    evidence document, which already holds everything the decision rests on."""
    key = signer()
    if key is None:
        return None
    rel, agent, av, pol = (
        evidence["release"],
        evidence["agent"],
        evidence["agent_version"],
        evidence["policy"],
    )
    evaluated, without = behavior_evaluated(evidence)
    reviews = evidence.get("reviews") or []
    predicate = {
        "decision": evidence["decision"],
        "reason": evidence["reason"],
        "decidedAt": evidence["decided_at"],
        "verifier": {"id": get_settings().attestation_verifier_id, "version": API_VERSION},
        "workspace": workspace,
        "release": {"id": rel["id"], "name": rel["name"], "decisionId": decision_id},
        "agent": {"slug": agent["slug"], "version": av["version"]},
        "policy": {
            "slug": pol["slug"],
            "version": pol["version"],
            "digest": pol["digest"],
            "approvedAt": (pol.get("approval") or {}).get("at"),  # the reviewer is not named
        },
        "tests": tests_read(evidence),
        # the artifact's last withdrawal when this was decided: a later one takes this decision back
        "withdrawal": evidence.get("withdrawal"),
        "evidence": {"digest": evidence_digest, "fingerprint": evidence["fingerprint"]},
        "rules": [{"rule": r.get("rule"), "status": r.get("status")} for r in rule_results],
        "reviews": {
            "approved": sum(1 for r in reviews if r.get("verdict") == "approve"),
            "rejected": sum(1 for r in reviews if r.get("verdict") == "reject"),
        },
        "behavior": {"evaluated": evaluated, "runsWithout": without},
    }
    name = (av.get("artifact") or {}).get("reference") or f"{agent['slug']}@{av['version']}"
    try:
        stmt = fmt.statement(name, rel["artifact_digest"], predicate)
    except ValueError:  # an artifact digest that is not <algorithm>:<hex> cannot be a subject
        return None
    return fmt.sign_statement(stmt, *key)


def summary(envelope: dict[str, Any] | None) -> dict[str, Any] | None:
    if not envelope:
        return None
    return {"key_id": envelope["signatures"][0]["keyid"], "digest": fmt.envelope_digest(envelope)}
