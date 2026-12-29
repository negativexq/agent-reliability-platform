"""A workspace's personal-data policy: what the platform masks on top of the built-in identifiers.

Card numbers, Turkish national ids and IBANs (checksum validated) are always masked. A workspace
can add the pattern-only types (email, phone), names and addresses, which are off by default because they
also match values that are not personal data, and its own rules: a name and a regular expression, such as
`customer_no` / `CUST-\\d{6}`. Masked values become `[CUSTOMER_NO]`, and every match leaves a
`{path, type, preview}` marker like the built-in types do.

Rules are run with RE2 (linear time, no back-references or lookaround), so a rule cannot stall
ingestion however it is written. The policy applies to data stored, and prompts sent, after it
changes: what was stored before is not masked again.
"""

import functools
import logging
import re
from dataclasses import dataclass, field, replace
from typing import Any, Literal
from uuid import UUID

import re2  # type: ignore[import-untyped]
from agentrel_guardrails import people, pii
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

log = logging.getLogger(__name__)
_NAME = re.compile(r"[a-z][a-z0-9_]{2,39}")
OPTIONAL_TYPES = ("email", "phone", *people.PEOPLE_TYPES)


class PiiRuleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(description="lowercase letters, digits and _; the mask tag is its upper case")
    pattern: str = Field(min_length=1)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not _NAME.fullmatch(v):
            raise ValueError("name: 3-40 lowercase letters, digits or _, starting with a letter")
        if v in pii.ALL_TYPES:
            raise ValueError(f"{v!r} is a built-in type: turn it on under types instead")
        return v

    @field_validator("pattern")
    @classmethod
    def _pattern(cls, v: str) -> str:
        if len(v) > 200:
            raise ValueError("a pattern has at most 200 characters")
        try:
            compiled = _compile(v)
        except re2.error as exc:
            raise ValueError(f"not a valid RE2 pattern ({_reason(exc)})") from exc
        if compiled.search("") is not None:
            raise ValueError("the pattern matches the empty string: it would mask nothing useful")
        return v


class PiiPolicyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    types: list[Literal["email", "phone", "person_name", "address"]] = Field(default_factory=list)
    rules: list[PiiRuleIn] = Field(default_factory=list, max_length=20)

    @field_validator("types")
    @classmethod
    def _types(cls, v: list[str]) -> list[str]:
        return sorted(set(v))

    @field_validator("rules")
    @classmethod
    def _rules(cls, v: list[PiiRuleIn]) -> list[PiiRuleIn]:
        names = [r.name for r in v]
        if dup := sorted({n for n in names if names.count(n) > 1}):
            raise ValueError(f"rule names used twice: {dup}")
        return v


@dataclass(frozen=True)
class PiiPolicy:
    """The compiled policy masking applies (built-in types are always included)."""

    types: tuple[str, ...] = tuple(sorted(pii.HIGH_CONFIDENCE))
    rules: tuple[tuple[str, Any], ...] = field(default=())
    # names and addresses learned from what is being masked, for that long only; None: nothing yet
    known: people.Known | None = field(default=None, repr=False, compare=False)

    @property
    def default(self) -> bool:
        return not self.rules and set(self.types) == pii.HIGH_CONFIDENCE

    @property
    def people(self) -> bool:
        return not set(people.PEOPLE_TYPES).isdisjoint(self.types)

    def knowing(self, *values: Any) -> "PiiPolicy":
        """This policy, with the names and addresses that `values` give away. For things that belong
        together: a name in a tool's result is then found in the reply too."""
        return replace(self, known=people.learn(values, self.known)) if self.people else self


DEFAULT_POLICY = PiiPolicy()


def _reason(exc: Exception) -> str:
    msg = exc.args[0] if exc.args else exc
    return msg.decode() if isinstance(msg, bytes) else str(msg)


@functools.lru_cache(maxsize=512)
def _compile(pattern: str) -> Any:
    return re2.compile(pattern)


def compile_policy(stored: dict[str, Any] | None) -> PiiPolicy:
    """The policy as stored on the workspace, compiled. A rule this version cannot compile (it
    was stored by another one) is skipped and logged: masking goes on with the rest."""
    stored = stored or {}
    types = set(pii.HIGH_CONFIDENCE) | {t for t in stored.get("types") or [] if t in OPTIONAL_TYPES}
    rules = []
    for r in stored.get("rules") or []:
        try:
            rules.append((str(r["name"]), _compile(str(r["pattern"]))))
        except (re2.error, KeyError, TypeError) as exc:
            log.warning(
                "skipping personal-data rule %r: %s", r.get("name") if isinstance(r, dict) else r, exc
            )
    return PiiPolicy(tuple(sorted(types)), tuple(rules))


def stored_policy(db: Session, workspace_id: UUID) -> dict[str, Any]:
    from agentrel_api.modules.identity.models import Workspace

    ws = db.get(Workspace, workspace_id)
    return dict(ws.pii_policy or {}) if ws is not None else {}


def load(db: Session, workspace_id: UUID) -> PiiPolicy:
    return compile_policy(stored_policy(db, workspace_id))
