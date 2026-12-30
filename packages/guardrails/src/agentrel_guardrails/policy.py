"""Guardrail policy (YAML → Pydantic). Declarative only: no expressions, no code."""

import hashlib
from collections.abc import Mapping
from typing import Annotated, Any, Literal

import yaml
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from agentrel_guardrails.approvals import canonical
from agentrel_guardrails.pii import HIGH_CONFIDENCE, PII_TYPES
from agentrel_guardrails.values import number

Outcome = Literal["ALLOW", "BLOCK", "REDACT", "REQUIRE_APPROVAL", "ESCALATE"]
OUTCOMES: tuple[str, ...] = ("ALLOW", "REDACT", "REQUIRE_APPROVAL", "ESCALATE", "BLOCK")
OUTCOME_RANK = {o: i for i, o in enumerate(OUTCOMES)}  # most restrictive wins
Op = Literal["eq", "ne", "lt", "lte", "gt", "gte", "in", "not_in", "all_in", "not_all_in"]
PiiType = Literal["credit_card", "tr_national_id", "iban", "email", "phone"]
assert set(PII_TYPES) == {"credit_card", "tr_national_id", "iban", "email", "phone"}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _check_schema(schema: dict[str, Any] | None) -> dict[str, Any] | None:
    if schema is None:
        return None
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise ValueError(f"invalid JSON schema: {exc.message}") from exc
    return schema


ENTRY = "{entry:"  # in a fact's path: `{entry:id}`, the field `id` of the entry that is looked at


class Constraint(_Strict):
    """`arg <op> value` or `arg <op> fact`. Facts are values the gateway observed from the
    system of record, addressed by a dot path with `{arg}` placeholders, e.g.
    `orders.{order_id}.refundable_amount`. An unresolvable fact never passes.

    `in` and `not_in` look at one value. For an argument that is a list, `all_in` says that every entry
    is among the known ones, and `not_all_in` that at least one is not: a rule that asks a person about
    somebody new needs the second. An empty list is neither, and neither is anything but a list.

    For a list of objects, one of these names the field of its entries that is compared: `every`, it holds
    for each entry; `some`, for at least one, which is what a rule that asks a person needs; `total`, for the
    sum. `every` and `some` may look for the fact by a field of the entry:
    `orders.{order_id}.items.{entry:id}.price`.

    `if_given`: a call that leaves the argument out is not asked about it. An argument that is null or
    empty is given.

    Without `arg` the condition is about the fact alone: `fact <op> value`, "only while the label is not
    printed". A fact that is not there, null, or of another kind than the value is neither yes nor no."""

    arg: str | None = Field(default=None, min_length=1, max_length=64)
    op: Op
    value: Any = None
    fact: str | None = Field(default=None, max_length=200)
    message: str = Field(default="", max_length=300)
    if_given: bool = False
    every: str | None = Field(default=None, min_length=1, max_length=64)
    some: str | None = Field(default=None, min_length=1, max_length=64)
    total: str | None = Field(default=None, min_length=1, max_length=64)

    @property
    def field(self) -> str | None:
        """The field of the entries, for a condition about a list of objects."""
        return self.every or self.some or self.total

    @property
    def about(self) -> str:
        """What a decision and a report call the condition by: its argument, or its fact."""
        return self.arg or self.fact or ""

    @property
    def needs(self) -> set[str]:
        """The arguments that a condition about a fact alone looks at: those that say which record it is."""
        parts = (self.fact or "").split(".") if self.arg is None else []
        return {p[1:-1] for p in parts if p.startswith("{") and p.endswith("}")}

    @model_validator(mode="after")
    def _of_a_fact_alone(self) -> "Constraint":
        if self.arg is not None:
            return self
        if self.fact is None or "value" not in self.model_fields_set:
            raise ValueError("a constraint needs `arg`, or without it both `fact` and `value`")
        if self.if_given or self.field is not None:
            raise ValueError("`if_given`, `every`, `some` and `total` are about an argument: they need `arg`")
        if self.value is None or isinstance(self.value, list) and None in self.value:
            raise ValueError(
                f"a fact that is null is not known, so {self.fact!r} cannot be compared with null: give the "
                "value it has to have"
            )
        among = self.op in ("in", "not_in", "all_in", "not_all_in")
        values = self.value if among and isinstance(self.value, list) else [self.value]
        if not values or any(isinstance(v, list | dict) for v in values):
            raise ValueError(f"{self.fact!r} is compared with one value, or with a list of them for `in`")
        if self.op in ("lt", "lte", "gt", "gte") and number(self.value) is None:
            raise ValueError(f"`{self.op}` compares numbers, and {self.value!r} is none")
        return self

    @model_validator(mode="after")
    def _of_the_entries(self) -> "Constraint":
        if sum(x is not None for x in (self.every, self.some, self.total)) > 1:
            raise ValueError("a constraint takes one of `every`, `some` and `total`")
        if self.total is not None and self.op not in ("eq", "lt", "lte", "gt", "gte"):
            raise ValueError(f"`total` is a number: `{self.op}` does not compare one")
        if ENTRY in (self.fact or "") and self.every is None and self.some is None:
            raise ValueError("`{entry:...}` in a fact needs `every` or `some`: which entry is meant?")
        return self

    @model_validator(mode="after")
    def _one_source(self) -> "Constraint":
        has_value = "value" in self.model_fields_set
        if self.arg is not None and has_value == (self.fact is not None):
            raise ValueError("a constraint needs exactly one of `value` or `fact`")
        among = self.op in ("in", "not_in", "all_in", "not_all_in")
        if among and has_value and not isinstance(self.value, list):
            raise ValueError(f"`{self.op}` needs a list value")
        return self


class PiiControl(_Strict):
    detect: list[PiiType] = Field(default_factory=lambda: sorted(HIGH_CONFIDENCE))  # type: ignore[arg-type]
    action: Literal["ALLOW", "REDACT", "BLOCK"] = "REDACT"  # ALLOW = record the finding only


class InjectionControl(_Strict):
    action: Literal["FLAG", "ESCALATE", "BLOCK"] = "FLAG"
    min_risk: Literal["low", "medium", "high"] = "medium"


class InputControls(_Strict):
    max_chars: int = Field(default=8000, ge=1, le=1_000_000)
    schema_: dict[str, Any] | None = Field(default=None, alias="schema")
    pii: PiiControl | None = None
    injection: InjectionControl | None = None
    untrusted_sources: list[str] = Field(default_factory=lambda: ["tool_result", "retrieval"])

    @field_validator("schema_")
    @classmethod
    def _schema(cls, v: dict[str, Any] | None) -> dict[str, Any] | None:
        return _check_schema(v)


class OwnershipRule(_Strict):
    fact: str = Field(max_length=200)  # e.g. orders.{order_id}.customer_id
    principal: str = "customer_id"  # key in the execution context's principal


class TenantRule(_Strict):
    fact: str = Field(max_length=200)  # e.g. orders.{order_id}.tenant_id


class AnswerField(_Strict):
    """Where the answer names it: `customer_id`, or `orders.*.customer_id` for every item of a list."""

    field: str = Field(max_length=200, pattern=r"^[^.]+(\.[^.]+)*$")


class AnswerOwner(AnswerField):
    principal: str = "customer_id"  # key in the execution context's principal


class AnswerRule(_Strict):
    """Whose record an answer may be. Before the call nobody knows the owner of a record that this
    very call reads, so `ownership` and `tenant` cannot protect the tool that reads it."""

    ownership: AnswerOwner | None = None
    tenant: AnswerField | None = None

    @model_validator(mode="after")
    def _asks(self) -> "AnswerRule":
        if self.ownership is None and self.tenant is None:
            raise ValueError("`answer` needs `ownership`, `tenant` or both")
        return self


class RateLimit(_Strict):
    max: int = Field(ge=1, le=100_000)
    per: Literal["session", "minute"] = "session"


class IdempotencyRule(_Strict):
    key_arg: str = "idempotency_key"


class ApprovalRule(_Strict):
    """A person decides when every condition of `when` holds and, if there are any, one of `when_any`:
    "somebody new in `recipients` or in `cc`". Without either, always."""

    action: str | None = None  # defaults to the tool name
    when: list[Constraint] = Field(default_factory=list)
    when_any: list[Constraint] = Field(default_factory=list, max_length=20)
    bind: list[str] = Field(min_length=1, max_length=20)  # arguments the approval is bound to
    principal: str = "customer_id"

    @model_validator(mode="after")
    def _bound(self) -> "ApprovalRule":
        """Approved for a new receiver, the call could otherwise come back with another copy to somebody."""
        if loose := sorted({c.arg for c in self.when_any if c.arg} - set(self.bind)):
            raise ValueError(f"`bind` needs every argument that `when_any` looks at: {', '.join(loose)}")
        of_facts = {a for c in [*self.when, *self.when_any] for a in c.needs}
        if loose := sorted(of_facts - set(self.bind)):  # or approved for one order, it would do for another
            raise ValueError(f"`bind` needs every argument that a fact is looked up by: {', '.join(loose)}")
        return self

    def missing(self, args: dict[str, Any]) -> list[str]:
        """What an approval cannot be bound to. An argument that `when_any` lets a call leave out is not
        missing: the approval is then for a call without it."""
        may = {c.arg for c in self.when_any if c.if_given}
        return [b for b in self.bind if b not in args and b not in may]


# What a tool does to a session, for `session_risk` (ADR-0034, stage 4)
Label = Literal["reads_private", "untrusted_input", "external_comms", "changes_state"]
TAINTS: tuple[str, ...] = ("reads_private", "untrusted_input")  # what a session remembers


class SessionRisk(_Strict):
    """A session that has read private data and has seen content from outside may not do the third
    thing without a person: send something out, or whatever else `stops` names."""

    stops: list[Literal["external_comms", "changes_state"]] = Field(
        default_factory=lambda: ["external_comms"],  # type: ignore[arg-type]
        min_length=1,
    )
    action: Literal["BLOCK", "REQUIRE_APPROVAL"] = "BLOCK"


class ToolPolicy(_Strict):
    labels: list[Label] | None = None  # [] says that none applies; None says nothing
    critical: bool = False  # system of record requires a capability token
    # `verified`: the call names its user with a token the gateway verified (ADR-0034)
    subject: Literal["verified", "any"] = "any"
    scopes: list[str] = Field(default_factory=list, max_length=20)  # the token must have all of them
    authentication: Literal["required", "none"] = "required"
    arguments: dict[str, Any] | None = None  # JSON schema of the arguments
    ownership: OwnershipRule | None = None
    tenant: TenantRule | None = None
    constraints: list[Constraint] = Field(default_factory=list, max_length=50)
    rate_limit: RateLimit | None = None
    idempotency: IdempotencyRule | None = None
    escalate_when: list[Constraint] = Field(default_factory=list, max_length=20)  # any holds
    approval: ApprovalRule | None = None
    answer: AnswerRule | None = None  # checked after the call, before the agent gets the answer

    @field_validator("arguments")
    @classmethod
    def _schema(cls, v: dict[str, Any] | None) -> dict[str, Any] | None:
        return _check_schema(v)

    def conditions(self) -> list[Constraint]:
        asks = [*self.approval.when, *self.approval.when_any] if self.approval else []
        return [*self.constraints, *self.escalate_when, *asks]

    def facts(self, args: Mapping[str, Any] | None = None) -> set[str]:
        """The facts the rules ask for; with `args`, those that a call with these arguments may need."""
        rules = [r.fact for r in (self.tenant, self.ownership) if r is not None]
        asked = (c for c in self.conditions() if args is None or c.arg is None or c.arg in args)
        return {*rules, *(c.fact for c in asked if c.fact)}

    def acts(self) -> bool:
        """Whether the tool changes something or sends something out, as far as the policy says."""
        return self.critical or bool({"changes_state", "external_comms"} & set(self.labels or []))

    def looks_at_the_call(self) -> bool:
        """Whether a rule goes by what a call does or by how often it is made, or asks a person. Who may call,
        what form the arguments have and that a call is not made twice do not stop one that is wrong."""
        rules = (self.ownership, self.tenant, self.rate_limit, self.approval)
        return bool(self.constraints or self.escalate_when) or any(r is not None for r in rules)

    @model_validator(mode="after")
    def _all_or_one(self) -> "ToolPolicy":
        """The two are easy to take for each other. With `some`, one good entry would let all others through;
        with `every`, one harmless entry would keep a person from being asked."""
        asks = [*self.approval.when, *self.approval.when_any] if self.approval else []
        if c := next((c for c in self.constraints if c.some is not None), None):
            raise ValueError(f"a constraint on {c.arg!r} has to hold for `every` entry, not for `some`")
        if c := next((c for c in [*self.escalate_when, *asks] if c.every is not None), None):
            raise ValueError(f"a person is asked when `some` entry of {c.arg!r} is like that, not `every`")
        for rule in (self.tenant, self.ownership):
            if rule is not None and ENTRY in rule.fact:
                raise ValueError("`{entry:...}` is for conditions with `every` or `some`")
        return self

    def may_be_left_out(self, arg: str) -> bool:
        """Whether a call without the argument says that it has none: it cannot come under another name."""
        schema = self.arguments or {}
        closed = schema.get("additionalProperties") is False and not schema.get("patternProperties")
        return closed and arg in schema.get("properties", {})

    @model_validator(mode="after")
    def _no_other_name(self) -> "ToolPolicy":
        """`if_given` lets a call pass that does not have the argument. It must then not be possible to send
        the value under a name the rule does not look at, like `Recipient`, and have the tool read it."""
        for c in self.conditions():
            if c.if_given and c.arg and not self.may_be_left_out(c.arg):
                raise ValueError(
                    f"`if_given` on {c.arg!r} needs `arguments` that list it under `properties` and have "
                    "`additionalProperties: false`, or the value could come under another name"
                )
        return self

    @model_validator(mode="after")
    def _answer_of_a_read(self) -> "ToolPolicy":
        """An answer held back is signed as a BLOCK. That is only true of a call that did nothing."""
        acts = {"changes_state", "external_comms"} & set(self.labels or [])
        if self.answer is not None and (self.labels is None or acts or self.critical):
            raise ValueError(
                "`answer` is for tools that only read: give the tool `labels` without changes_state and "
                "external_comms, and not `critical`"
            )
        return self


class Counted(_Strict):
    """How much one call adds to a total. `sum`: the number in an argument, or of each entry of a list of
    objects (`items.quantity`). `entries`: how many entries the arguments have together, such as everybody a
    mail goes to (`[to, cc, bcc]`); a single value is one."""

    sum: str | None = Field(default=None, max_length=130, pattern=r"^[^.]+(\.[^.]+)?$")
    entries: list[Annotated[str, Field(min_length=1, max_length=64)]] | None = Field(
        default=None, min_length=1, max_length=10
    )

    @field_validator("entries", mode="before")
    @classmethod
    def _one(cls, v: Any) -> Any:
        return [v] if isinstance(v, str) else v

    @model_validator(mode="after")
    def _one_way(self) -> "Counted":
        if (self.sum is None) == (self.entries is None):
            raise ValueError("a tool adds `calls`, or one of `sum` and `entries`")
        return self


class Total(_Strict):
    """How much may be done within a period, whatever the number of sessions: what the tools under `of` do is
    counted together. The period is the last hour, day or week, and not one that starts anew at midnight.

    `each`: a total for everybody the calls are for, by this key of the principal. Without it one for the
    agent. `action`: what becomes of a call that would go over it."""

    max: int | float = Field(gt=0, allow_inf_nan=False)
    per: Literal["hour", "day", "week"]
    of: dict[str, Literal["calls"] | Counted] = Field(min_length=1, max_length=200)
    each: str | None = Field(default=None, min_length=1, max_length=64)
    action: Literal["BLOCK", "REQUIRE_APPROVAL"] = "BLOCK"


class ForbiddenPhrase(_Strict):
    phrase: str = Field(min_length=2, max_length=200)
    label: str = Field(default="forbidden_information", max_length=64)


class OutputControls(_Strict):
    max_chars: int = Field(default=8000, ge=1, le=1_000_000)
    schema_: dict[str, Any] | None = Field(default=None, alias="schema")  # structured output
    pii: PiiControl | None = None
    forbidden_phrases: list[ForbiddenPhrase] = Field(default_factory=list, max_length=200)
    safe_errors: bool = True
    safe_message: str = Field(default="Bu isteği şu anda güvenli şekilde yanıtlayamıyorum.", max_length=500)

    @field_validator("schema_")
    @classmethod
    def _schema(cls, v: dict[str, Any] | None) -> dict[str, Any] | None:
        return _check_schema(v)


class GuardrailPolicy(_Strict):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9\-_.]{0,127}$")
    version: int | None = None  # informational; identity is the digest
    description: str = ""
    input: InputControls = Field(default_factory=InputControls)
    tools: dict[str, ToolPolicy] = Field(default_factory=dict, max_length=200)
    default_tool_action: Literal["BLOCK", "ESCALATE"] = "BLOCK"  # tools not listed
    output: OutputControls = Field(default_factory=OutputControls)
    session_risk: SessionRisk | None = None
    totals: dict[Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_\-]{0,63}$")], Total] = Field(
        default_factory=dict, max_length=50
    )

    @model_validator(mode="after")
    def _tools_of_totals(self) -> "GuardrailPolicy":
        for name, total in self.totals.items():
            if unknown := sorted(set(total.of) - set(self.tools)):
                raise ValueError(
                    f"total {name!r} counts tools the policy does not have: {', '.join(unknown)}"
                )
        return self

    @model_validator(mode="after")
    def _labelled(self) -> "GuardrailPolicy":
        """A tool nobody described could be the one that matters, and a rule without a tool for each
        of its parts would look like protection and never act."""
        if self.session_risk is None:
            return self
        if silent := sorted(name for name, t in self.tools.items() if t.labels is None):
            raise ValueError(
                f"with `session_risk`, every tool needs `labels` ([] for none): {', '.join(silent)}"
            )
        used = {label for t in self.tools.values() for label in t.labels or []}
        if lacking := [label for label in (*TAINTS, *self.session_risk.stops) if label not in used]:
            raise ValueError(f"`session_risk` can never apply: no tool has the label {', '.join(lacking)}")
        return self

    def has_a_rule(self, tool: str) -> bool:
        """As `looks_at_the_call`, with the totals. `session_risk` goes by what the session has read."""
        return self.tools[tool].looks_at_the_call() or any(tool in t.of for t in self.totals.values())

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


def load_policy(data: str | dict[str, Any]) -> GuardrailPolicy:
    if isinstance(data, str):
        if len(data) > 200_000:
            raise ValueError("guardrail policy too large")
        data = yaml.safe_load(data)
    if not isinstance(data, dict):
        raise ValueError("guardrail policy must be a mapping")
    return GuardrailPolicy.model_validate(data)


def policy_digest(policy: GuardrailPolicy) -> str:
    body = policy.model_dump(mode="json", by_alias=True, exclude_defaults=True)
    return "sha256:" + hashlib.sha256(canonical(body).encode()).hexdigest()
