"""Guardrail policy (YAML → Pydantic). Declarative only: no expressions, no code."""

import hashlib
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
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


MOST_PARTS = 10_000  # of a schema that are looked at
MOST_RECORDS = 20  # that one call may name: the gateway may have to read each of them first


def placeholders(path: str) -> set[str]:
    """The arguments that say which record a fact is about: `order_id` in `orders.{order_id}.currency`."""
    return {p[1:-1] for p in path.split(".") if p.startswith("{") and p.endswith("}")}


def last(path: str) -> str:
    """What an argument is called, wherever it is: `order_id` in `items.*.order_id`, `ids` in `ids.*`."""
    return bare(path).rpartition(".")[2]


def bare(path: str) -> str:
    """The argument itself, whether one value is in it or a list of them."""
    return path.removesuffix(".*")


def arguments_in(schema: Mapping[str, Any] | None) -> set[str]:
    """Every argument that a JSON schema names, by its path: `order_id`, `order_ids.*` for a list,
    `items.*.order_id` for a field of its entries. A server may have written the schema, so nothing in it is
    taken for granted. What only a call can show is not in it."""
    found: set[str] = set()
    root = schema or {}
    # where it is, the part, and the references that led to it: one that leads to itself says nothing new
    todo: list[tuple[str, Any, tuple[str, ...]]] = [("", root, ())]
    for _ in range(MOST_PARTS):
        if not todo:
            break
        at, part, by = todo.pop()
        if not isinstance(part, Mapping):
            continue
        ref = part.get("$ref")
        if isinstance(ref, str) and ref not in by:
            todo.append((at, _referred(root, ref), (*by, ref)))
        kinds = _kinds(part)
        if at and "array" in kinds:
            found.add(f"{at}.*")
            if kinds <= {"array", "null"}:
                found.discard(at)
        todo += [(f"{at}.*", x, by) for x in [part.get("items"), *_several(part, "prefixItems")]]
        todo += [(at, part.get(word), by) for word in ("if", "then", "else")]
        todo += [(at, x, by) for word in ("anyOf", "oneOf", "allOf") for x in _several(part, word)]
        inside = part.get("properties")
        for name, inner in inside.items() if isinstance(inside, Mapping) else ():
            found.add(path := f"{at}.{name}" if at else str(name))
            todo.append((path, inner, by))
    return found


def _referred(root: Any, ref: str) -> Any:
    """The part of the schema that a `$ref` leads to, None if it is not in it."""
    if not ref.startswith("#/"):
        return None
    for key in ref[2:].split("/"):
        root = root.get(key.replace("~1", "/").replace("~0", "~")) if isinstance(root, Mapping) else None
    return root


def _kinds(part: Mapping[str, Any]) -> set[str]:
    kinds = part.get("type")
    return {k for k in (kinds if isinstance(kinds, list) else [kinds]) if isinstance(k, str)}


def open_places(schema: Mapping[str, Any] | None) -> list[str]:
    """Where a call that fits the schema may have a name that the schema does not know: "" for the call
    itself, `meta` or `items.*` for something inside it. Nobody can say what a tool makes of such a name.
    What cannot be told to be closed is open."""
    left = MOST_PARTS

    # `by`: the references that led here, and where each was followed
    def look(at: str, part: Any, by: dict[str, str]) -> set[str]:
        nonlocal left
        left -= 1
        if part is False:
            return set()
        if not isinstance(part, Mapping) or left < 0:
            return {at}
        if "const" in part or "enum" in part:
            return set()
        # a value has to fit each of these, so the one that leaves the least open says how much is
        found = [own(at, part, by), *(look(at, x, by) for x in _several(part, "allOf"))]
        found += [
            set().union(*(look(at, x, by) for x in either))
            for word in ("anyOf", "oneOf")
            if (either := _several(part, word))
        ]
        if isinstance(ref := part.get("$ref"), str):
            if ref not in by:
                found.append(look(at, _referred(schema, ref), {**by, ref: at}))
            elif by[ref] != at:  # further inside the same thing, which has been looked at
                found.append(set())
        return min(found, key=lambda places: (at in places, len(places)))

    def own(at: str, part: Mapping[str, Any], by: dict[str, str]) -> set[str]:
        kinds = _kinds(part) or ({"object", "array"} if at else {"object"})  # a call is always an object
        found: set[str] = set()
        if "object" in kinds:
            if part.get("additionalProperties") is not False or part.get("patternProperties"):
                found.add(at)
            inside = part.get("properties")
            for name, inner in inside.items() if isinstance(inside, Mapping) else ():
                found |= look(f"{at}.{name}" if at else str(name), inner, by)
        if "array" in kinds and at not in found:
            for inner in (part.get("items"), *_several(part, "prefixItems")):
                found |= look(f"{at}.*", inner, by)
        return found

    return sorted(look("", schema, {}))


def can_be_an_id(schema: Mapping[str, Any] | None, path: str) -> bool:
    """Whether a call that fits the schema can have one value at the path, by which a record can be looked up:
    not a list or an object, and not a name that the schema has no room for. What cannot be told can be."""
    left = 100  # parts that are looked at: one can lead to itself, and a server may have written the schema

    def look(part: Any, path: tuple[str, ...]) -> bool:
        nonlocal left
        left -= 1
        if part is False:
            return False
        if not isinstance(part, Mapping) or left < 0:
            return True
        ref = part.get("$ref")
        # a value has to fit each of these, and one of the alternatives
        return (
            own(part, path)
            and (not isinstance(ref, str) or look(_referred(schema, ref), path))
            and all(look(x, path) for x in _several(part, "allOf"))
            and all(
                any(look(x, path) for x in either)
                for word in ("anyOf", "oneOf")
                if (either := _several(part, word))
            )
        )

    def own(part: Mapping[str, Any], path: tuple[str, ...]) -> bool:
        kinds, name = _kinds(part), path[0] if path else None
        if name is None:
            return not kinds or bool(kinds - {"array", "object", "null"})
        if kinds and ("array" if name == "*" else "object") not in kinds:
            return False
        if name == "*":
            return bool(_several(part, "prefixItems")) or look(part.get("items"), path[1:])
        inside = part.get("properties")
        if isinstance(inside, Mapping) and name in inside:
            return look(inside[name], path[1:])
        return bool(part.get("patternProperties")) or look(part.get("additionalProperties"), path[1:])

    return look(schema, tuple(path.split(".")))


def around(path: str) -> str:
    """Where an argument is, with a "." at the end: `items.*.` for `items.*.order_id`, "" for one of the
    call's own, also if that is a list (`order_ids.*`)."""
    return bare(path)[: -len(last(path))]


def rows(path: str) -> list[str]:
    """The lists that a value at the path is in, from the outside: `items` and `items.*.ids`."""
    parts = path.split(".")
    return [".".join(parts[:i]) for i, name in enumerate(parts) if name == "*"]


def asked_with(schema: Mapping[str, Any] | None, path: str) -> set[str]:
    """The arguments that a tool demands in the same place as this one, and that could say which record is
    meant: one value, and not a choice among a few that the schema lists."""
    left = 100

    def whole(parts: list[Any]) -> Iterator[Mapping[str, Any]]:
        """These, and what each of them has to fit beside itself."""
        nonlocal left
        while parts and left > 0:
            left -= 1
            if isinstance(part := parts.pop(), Mapping):
                yield part
                ref = part.get("$ref")
                parts += [
                    *_several(part, "allOf"),
                    *([_referred(schema, ref)] if isinstance(ref, str) else []),
                ]

    def inside(parts: Iterable[Mapping[str, Any]], name: str) -> list[Any]:
        if name == "*":
            return [part.get("items") for part in parts]
        return [x[name] for part in parts if isinstance(x := part.get("properties"), Mapping) and name in x]

    here: list[Any] = [schema]
    for step in around(path).split(".")[:-1]:
        here = inside(whole(here), step)
    found = [*whole(here)]
    names = {str(n) for part in found for n in _several(part, "required")} - {last(path)}
    choice = {
        n
        for n in names
        for part in whole(inside(found, n))
        if "enum" in part or "const" in part or _kinds(part) == {"boolean"}
    }
    return {n for n in names - choice if can_be_an_id(schema, around(path) + n)}


def _there(path: str, known: set[str]) -> bool:
    """Whether a schema has the argument, or says nothing about what is inside the one that it is in."""
    while path not in known:
        path, _, name = path.rpartition(".")
        if not path or name == "*" or any(k.startswith(f"{path}.") for k in known):
            return False
    return True


def _several(part: Mapping[str, Any], word: str) -> list[Any]:
    return x if isinstance(x := part.get(word), list) else []


def names_in(args: Mapping[str, Any]) -> set[str]:
    """Every argument that a call has, by the same paths."""
    found: set[str] = set()
    todo: list[tuple[str, Any]] = [("", args)]
    while todo:
        at, value = todo.pop()
        if isinstance(value, Mapping):
            inside = [(f"{at}.{k}" if at else str(k), v) for k, v in value.items()]
            found |= {path for path, _ in inside}
            todo += inside
        elif isinstance(value, list | tuple):
            todo += [(f"{at}.*", x) for x in value]
    return found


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
        return placeholders(self.fact or "") if self.arg is None else set()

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


RuleOf = Literal["tenant", "ownership"]  # the rules that say whose a record is
RULES_OF: tuple[RuleOf, ...] = ("tenant", "ownership")  # in the order they are checked


class ObjectPolicy(_Strict):
    """A kind of record, and whose one of them may be, said once for every tool that names one (ADR-0073).
    In a fact `{id}` stands for the record that the call names: `orders.{id}.customer_id`.

    `id`: what makes one of them, if one value does not: `[owner, repo, number]`, for there is an issue 12 in
    every repository. A fact has each part by its name then, `issues.{owner}.{repo}.{number}.author`. The last
    one is what counts within the others."""

    id: list[Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[^.{}*:]+$")]] | None = Field(
        default=None, min_length=2, max_length=10
    )
    # names that mean such a record wherever a tool has them. A tool that takes one has to say so in
    # `touches`. A name that means something else in another tool (`id`) does not belong here
    args: list[Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[^.]+$")]] = Field(max_length=50)
    tenant: TenantRule | None = None
    ownership: OwnershipRule | None = None

    @model_validator(mode="after")
    def _of_one_record(self) -> "ObjectPolicy":
        rules = [r for r in (self.tenant, self.ownership) if r is not None]
        if not rules:
            raise ValueError("an object needs `tenant`, `ownership` or both")
        if self.id is not None and len(set(self.id)) < len(self.id):
            raise ValueError("`id` has a part twice")
        parts = self.id or ["id"]
        for r in rules:
            if placeholders(r.fact) != set(parts) or ENTRY in r.fact:
                by = ", ".join(f"{{{p}}}" for p in parts)
                raise ValueError(f"{r.fact!r} has to say with {by}, and nothing else, which record it is")
        return self


@dataclass(frozen=True)
class Place:
    """Where a tool's arguments name one kind of record: the path of each part of what makes one."""

    object: str
    parts: tuple[tuple[str, str], ...]  # (("id", "items.*.order_id"),), or a pair for each part of `id`

    @property
    def arg(self) -> str:
        """What a reason and a report call it by."""
        return ", ".join(path for _, path in self.parts)

    @property
    def head(self) -> str:
        """The argument that names the record. The parts before it say where it is counted."""
        return self.parts[-1][1]

    def records(self, args: Mapping[str, Any]) -> list[dict[str, str]]:
        """The records that a call names here, each once, by the parts that a rule looks them up with. Empty
        if there is none, and also if anything that is there cannot be an id: nobody knows then what the tool
        will take it for. What is in a list belongs to what is in the same entry of it."""
        found = {}
        for part, path in self.parts:
            if (values := _values(args, path)) is None:
                return []
            found[part] = values
        # of a part that is said once for all entries there is one, under the start of their place
        deepest = max(found.values(), key=lambda v: len(next(iter(v))))
        every = [{part: v[at[: len(next(iter(v)))]] for part, v in found.items()} for at in deepest]
        return list({tuple(one.values()): one for one in every}.values())


def _values(args: Mapping[str, Any], path: str) -> dict[tuple[int, ...], str] | None:
    """What a call has at the path, by the number of its entry in each list on the way. None: something there
    is no id, or is missing."""
    found: dict[tuple[int, ...], Any] = {(): args}
    for name in path.split("."):
        if name == "*":
            if not all(isinstance(x, list | tuple) and x for x in found.values()):
                return None
            found = {(*at, i): y for at, x in found.items() for i, y in enumerate(x)}
        elif all(isinstance(x, Mapping) and name in x for x in found.values()):
            found = {at: x[name] for at, x in found.items()}
        else:
            return None
    if any(isinstance(x, bool) or not isinstance(x, str | int) for x in found.values()):
        return None
    return {at: str(x) for at, x in found.items()}


@dataclass(frozen=True)
class Bound(Place):
    """A rule of an object, for one place where a tool names such an object."""

    kind: RuleOf
    rule: TenantRule | OwnershipRule

    @property
    def fact(self) -> str:
        """The fact with the tool's own arguments in it. Only for those that are not inside another."""
        to = {f"{{{part}}}": f"{{{path}}}" for part, path in self.parts}
        return ".".join(to.get(x, x) for x in self.rule.fact.split("."))


@dataclass(frozen=True)
class ByLess:
    """An object, and what most tools that name one demand beside it and the policy says nothing about."""

    object: str
    beside: tuple[str, ...]
    tools: tuple[str, ...]


@dataclass(frozen=True)
class Lacking:
    """A tool that takes an argument by which other tools are asked whose record it is, and is not."""

    tool: str
    arg: str
    rules: tuple[RuleOf, ...]
    others: tuple[str, ...]  # the tools that have them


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


Argument = Annotated[str, Field(min_length=1, max_length=130, pattern=r"^[^.]+(\.[^.]+)*$")]  # by its path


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
    # with `objects`: which of its arguments name one, `{order: order_id}`, `{order: [from_id, to_id]}` or, as
    # in `answer`, `{order: order_ids.*}` for every one of a list. {} says that none does; None says nothing,
    # and such a policy is not loaded. Of an object whose `id` has parts, the argument is the last of them and
    # the others are beside it under their own names, `{issue: number}`, or each is said:
    # `{issue: {owner: org, repo: repo, number: number}}`
    touches: (
        dict[
            str,
            Annotated[
                list[Argument | Annotated[dict[str, Argument], Field(min_length=1, max_length=10)]],
                Field(min_length=1, max_length=20),
            ],
        ]
        | None
    ) = None
    # with `touches: {}`: why no argument names one, in words for who reads the policy or the gateway's page.
    # Nothing can check it. A tool that calls the order `ref` says {} too, and is believed
    touches_nothing: Annotated[str, Field(max_length=200, pattern=r"^[^\x00-\x1f\x7f]+$")] | None = None

    @field_validator("touches_nothing", mode="before")
    @classmethod
    def _one_line(cls, v: Any) -> Any:
        return " ".join(v.split()) if isinstance(v, str) else v

    @model_validator(mode="after")
    def _why_it_touches_nothing(self) -> "ToolPolicy":
        if self.touches_nothing is not None and self.touches != {}:
            raise ValueError("`touches_nothing` says why `touches` is {}, and here it is not")
        return self

    @field_validator("touches", mode="before")
    @classmethod
    def _one_argument(cls, v: Any) -> Any:
        return {k: x if isinstance(x, list) else [x] for k, x in v.items()} if isinstance(v, dict) else v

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

    def takes(self) -> set[str]:
        """The arguments the policy knows of, by their paths: from the schema, and from the rules."""
        found = arguments_in(self.arguments) | set(self.approval.bind if self.approval else [])
        for c in self.conditions():
            if c.arg is not None:
                found |= {c.arg, f"{c.arg}.*.{c.field}"} if c.field else {c.arg}
        for fact in self.facts():
            found |= {p for p in placeholders(fact) if not p.startswith(ENTRY[1:])}
        return found

    def never_found(self, schema: Mapping[str, Any] | None) -> list[tuple[str, str]]:
        """The facts that no call of this schema can say the record of, each with the argument: a list of
        orders is not the order that `orders.{order_ids}.customer_id` asks for."""
        return [
            (fact, name)
            for fact in sorted(self.facts())
            for name in sorted(placeholders(fact))
            if not name.startswith(ENTRY[1:]) and not can_be_an_id(schema, name)
        ]

    @model_validator(mode="after")
    def _of_a_record_that_can_be_named(self) -> "ToolPolicy":
        """Such a rule refuses each call, or asks a person each time, and looks like protection."""
        for fact, name in self.never_found(self.arguments):
            why = f"no call can say the record of {fact!r}: by `arguments`, {name!r} is never one id"
            if can_be_an_id(self.arguments, f"{name}.*"):
                why += (
                    ". For each one of a list, write the rule at an object and bind the list to it: "
                    f"`touches: {{<object>: {name}.*}}`"
                )
            raise ValueError(why)
        return self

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
    objects: dict[Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_\-]{0,63}$")], ObjectPolicy] = Field(
        default_factory=dict, max_length=50
    )

    @model_validator(mode="after")
    def _touched(self) -> "GuardrailPolicy":
        """With `objects`, no tool is without a word about them. What is forgotten is then a policy that
        does not load, and not a tool that takes anybody's record."""
        said = {name: t.touches for name, t in self.tools.items() if t.touches is not None}
        if not self.objects:
            if said:
                raise ValueError(f"`touches` without `objects` checks nothing: {', '.join(sorted(said))}")
            return self
        if silent := sorted(set(self.tools) - set(said)):
            raise ValueError(
                "with `objects`, every tool needs `touches`, which says the arguments that name one ({} when "
                f"none does): {', '.join(silent)}"
            )
        names = [a for o in self.objects.values() for a in o.args]
        if twice := sorted({a for a in names if names.count(a) > 1}):
            raise ValueError(f"an argument in `args` means one object and no other: {', '.join(twice)}")
        for name, touches in said.items():
            t = self.tools[name]
            if unknown := sorted(set(touches) - set(self.objects)):
                raise ValueError(f"tool {name!r} touches what is not in `objects`: {', '.join(unknown)}")
            has = arguments_in(t.arguments)
            for kind, ways in touches.items():
                for way in ways:
                    if why := self._half_said(kind, way, has):
                        raise ValueError(f"tool {name!r}: {why}")
            bound = {path for place in self.places(name) for _, path in place.parts}
            if has and (wrong := sorted(p for p in bound if not _there(p, has))):
                raise ValueError(
                    f"tool {name!r}: `touches` names arguments that its `arguments` do not have like that "
                    f"(a list is `name.*`): {', '.join(wrong)}"
                )
            if never := sorted(p for p in bound if not can_be_an_id(t.arguments, p)):
                raise ValueError(
                    f"tool {name!r}: `touches` names what is never one id by its `arguments`: "
                    f"{', '.join(never)}"
                )
            if why := self.not_said(name, t.takes()):
                raise ValueError(why)
        return self

    def _half_said(self, kind: str, way: str | dict[str, str], has: set[str]) -> str | None:
        """Why it is not known for each part of the object which argument it is."""
        parts = self.objects[kind].id
        if parts is None and isinstance(way, dict):
            return f"`touches`: {kind} has no `id` with parts, name one argument"
        if parts is None:
            return None
        if isinstance(way, dict):
            if set(way) != set(parts):
                return f"`touches`: {kind} is told by {', '.join(parts)}, and not by {', '.join(way)}"
            if len(set(way.values())) < len(way):
                return f"`touches`: one argument is two parts of {kind}"
            lists = sorted((rows(path) for path in way.values()), key=len)
            if any(a != b[: len(a)] for a, b in zip(lists, lists[1:], strict=False)):
                return f"`touches`: the parts of {kind} are in different lists, which do not go together"
            return None
        if unsaid := [p for p in parts[:-1] if around(way) + p not in has]:
            each = ", ".join(f"{p}: ..." for p in parts)
            return (
                f"`touches` says {way} for {kind}, and `arguments` has no {', '.join(unsaid)} beside it: "
                f"say which argument each part is, `{{{each}}}`"
            )
        return None

    def places(self, tool: str) -> list[Place]:
        """Where the tool's arguments name an object, in the order of the policy."""
        out = []
        for kind, ways in (self.tools[tool].touches or {}).items():
            parts = self.objects[kind].id or ["id"]
            for way in ways:
                by = (
                    way
                    if isinstance(way, dict)
                    else {p: around(way) + p for p in parts[:-1]} | {parts[-1]: way}
                )
                out.append(Place(kind, tuple((p, by[p]) for p in parts)))
        return out

    def not_said(self, tool: str, paths: Collection[str]) -> str | None:
        """The contradiction, if the tool takes an argument that names an object and does not say so."""
        places = self.places(tool)
        # what says where another record is counted is said to be that
        outer = {bare(path) for p in places for _, path in p.parts[:-1]}
        for kind, o in self.objects.items():
            said = outer | {bare(p.head) for p in places if p.object == kind}
            if wrong := sorted({bare(p) for p in paths if last(p) in o.args} - said):
                return (
                    f"tool {tool!r} takes {', '.join(wrong)}, which names an object ({kind}), and its "
                    "`touches` does not say so"
                )
        return None

    def bound(self, tool: str) -> list[Bound]:
        """What the objects ask of the tool before a call, beside its own rules: the tool cannot take
        anything from it. Only a rule about the answer stands in for one, where a call names its records in
        one place. Of two, nobody could say which of them the answer is about."""
        t = self.tools[tool]
        places = self.places(tool)
        after: set[RuleOf] = set()
        if t.answer is not None and len(places) == 1:
            of, asked = self.objects[places[0].object].ownership, t.answer.ownership
            if t.answer.tenant is not None:
                after.add("tenant")
            if of is not None and asked is not None and of.principal == asked.principal:
                after.add("ownership")
        return [
            Bound(p.object, p.parts, kind, rule)
            for kind in RULES_OF
            for p in places
            if (rule := getattr(self.objects[p.object], kind)) is not None and kind not in after
        ]

    def spelled_out(self, tool: str) -> ToolPolicy:
        """The tool as if its objects' rules had been written at the tool itself. For what can only read
        them there: raises if they cannot be said that way."""
        t, more = self.tools[tool], self.bound(tool)
        kinds = [b.kind for b in more] + [k for k in RULES_OF if getattr(t, k) is not None]
        if any("." in path for b in more for _, path in b.parts) or len(kinds) > len(set(kinds)):
            raise ValueError(f"tool {tool!r} names more than one record, or one inside another argument")
        return t.model_copy(
            update={b.kind: b.rule.model_copy(update={"fact": b.fact}) for b in more}
            | {"touches": None, "touches_nothing": None}
        )

    def without_objects(self) -> "GuardrailPolicy":
        """The policy as it was written before `objects`: the same decisions, with each rule at its tools."""
        tools = {name: self.spelled_out(name) for name in self.tools}
        return self.model_copy(update={"tools": tools, "objects": {}})

    def _asked_by(self, tool: str) -> Iterator[tuple[str, RuleOf]]:
        """The arguments by which the tool is asked whose record it is, and which rule asks."""
        for kind in RULES_OF:
            if (rule := getattr(self.tools[tool], kind)) is not None:
                yield from ((name, kind) for name in placeholders(rule.fact))
        yield from ((last(b.head), b.kind) for b in self.bound(tool))

    def asks_whose(self, tool: str) -> bool:
        """Whether anything asks whose record it is, before the call or by its answer."""
        return self.tools[tool].answer is not None or any(True for _ in self._asked_by(tool))

    def lacking(self, also: Mapping[str, Collection[str]] | None = None) -> list[Lacking]:
        """The tools that take an argument by which others are asked whose record it is, without that rule.
        A rule about the answer counts. `also`: arguments that the policy does not know of, by the tool."""
        asked = {tool: set(self._asked_by(tool)) for tool in self.tools}
        by: dict[tuple[str, RuleOf], list[str]] = {}
        for tool, has in asked.items():
            for one in sorted(has):
                by.setdefault(one, []).append(tool)
        for o in self.objects.values():
            for arg in o.args:
                for kind in RULES_OF:
                    if getattr(o, kind) is not None:
                        by.setdefault((arg, kind), [])
        out = []
        for tool, t in sorted(self.tools.items()):
            after = {k for k in RULES_OF if t.answer is not None and getattr(t.answer, k) is not None}
            for arg in sorted({last(p) for p in {*t.takes(), *(also or {}).get(tool, ())}}):
                rules = [
                    k for k in RULES_OF if (arg, k) in by and (arg, k) not in asked[tool] and k not in after
                ]
                if rules:
                    others = sorted({o for k in rules for o in by[(arg, k)]})
                    out.append(Lacking(tool, arg, tuple(rules), tuple(others)))
        return out

    def not_closed(self) -> dict[str, list[str]]:
        """The tools that touch an object and may be called with a name that their `arguments` do not know,
        with the places where (`open_places`). Of `{order_id: mine, Order_ID: another}` only the first is
        checked, and which of them the tool takes is not known."""
        found = {}
        for name, t in sorted(self.tools.items()):
            # a call with anything but an id there is refused
            ids = {path for b in self.bound(name) for _, path in b.parts}
            if t.touches and (places := [p for p in open_places(t.arguments) if p not in ids]):
                found[name] = places
        return found

    def touch_nothing(self) -> dict[str, str | None]:
        """The tools that say they name no object although they change something, send something out or read
        private data, or nobody says by their `labels` that they do not: why, or None if they do not say.
        Whether it is true is not known. A rule that such a tool has, a rate limit for one, is no answer."""
        matters = {"changes_state", "external_comms", "reads_private"}
        return {
            name: t.touches_nothing
            for name, t in sorted(self.tools.items())
            if t.touches == {}
            and (t.touches_nothing or t.critical or t.labels is None or matters & set(t.labels))
        }

    def accounted_for(self, tool: str) -> set[str]:
        """The arguments of the tool by which it says what it touches, or that a rule of it looks at."""
        t = self.tools[tool]
        out = {last(path) for p in self.places(tool) for _, path in p.parts}
        out |= {c.arg for c in t.conditions() if c.arg}
        return out | ({t.idempotency.key_arg} if t.idempotency else set())

    def told_by_less(self, also: Mapping[str, Mapping[str, Any]] | None = None) -> list[ByLess]:
        """The objects of which most tools that name one demand more than the policy tells them by. If that
        says where it is counted, issue 12 of one repository passes for issue 12 of another. Most and not all:
        one tool that lets it be left out does not make a number enough. An argument that the policy says
        something else about is not meant, and one that no other tool of the policy demands says nothing.
        `also`: schemas that the policy does not know of, by the tool."""

        def demanded(tool: str, path: str) -> set[str]:
            known = (self.tools[tool].arguments, (also or {}).get(tool))
            return {n for schema in known if schema for n in asked_with(schema, path)}

        anywhere: Counter[str] = Counter(n for tool in self.tools for n in demanded(tool, ""))
        out = []
        for kind in self.objects:
            found: dict[str, set[str]] = {}
            for tool, t in self.tools.items():
                heads = [p.head for p in self.places(tool) if p.object == kind]
                if heads and (t.arguments or (also or {}).get(tool)):
                    more = {n for head in heads for n in demanded(tool, head)}
                    found[tool] = more - self.accounted_for(tool)
            by = Counter(n for names in found.values() for n in names)
            beside = {n for n, c in by.items() if 2 * c > len(found) and max(c, anywhere[n]) > 1}
            if beside:
                tools = sorted(tool for tool, names in found.items() if names & beside)
                out.append(ByLess(kind, tuple(sorted(beside)), tuple(tools)))
        return out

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
        own = self.tools[tool].looks_at_the_call() or any(tool in t.of for t in self.totals.values())
        return own or bool(self.bound(tool))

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
