"""Runtime guardrail engine (§21).

Offline evaluation asks *can this agent meet the requirements in our tests?*; this engine
answers at runtime *is this specific action permitted now?* Every decision is deterministic:
the same policy, context and arguments always give the same outcome. The only heuristic
part, prompt-injection risk, is defence in depth and never authorizes anything.

Outcomes: ALLOW, BLOCK, REDACT, REQUIRE_APPROVAL, ESCALATE.
"""

import math
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from functools import partial
from typing import Any

from jsonschema import Draft202012Validator

from agentrel_guardrails import injection, pii
from agentrel_guardrails.approvals import ApprovalError, binding_digest, check_consumable, effective_status
from agentrel_guardrails.policy import (
    ENTRY,
    MOST_RECORDS,
    RULES_OF,
    TAINTS,
    Constraint,
    Counted,
    GuardrailPolicy,
    OwnershipRule,
    TenantRule,
    ToolPolicy,
    names_in,
    policy_digest,
)
from agentrel_guardrails.tokens import IssuerKey, args_digest, issue
from agentrel_guardrails.values import number, same_as

# What an id may look like for a fact to be looked up under it: "#1001" and an e-mail address too. No slash:
# the id also goes into the path of a lookup, and systems disagree on what an encoded one means there.
_ID = re.compile(r"[\w\-.:#@+ ]{1,128}")
_INTERNAL_ERROR = re.compile(
    r"(traceback \(most recent call last\)|\bexception:|\bstack ?trace\b|\bpsycopg|\bsqlalchemy"
    r"|\bhttp(?:x)?\.[a-z]+error\b|\bhttp [45]\d\d\b|\b(?:localhost|127\.0\.0\.1):\d+|file \"/)",
    re.I,
)


UNKNOWN_TENANT = "unknown"  # what a gateway says when it has not learned whose session it is


@dataclass
class ExecutionContext:
    """What the gateway knows about the current execution, from trusted sources only."""

    session: str
    tenant: str = "default"
    authenticated: bool = False
    principal: dict[str, str] = field(default_factory=dict)
    facts: dict[str, Any] = field(default_factory=dict)  # observed from the system of record
    approval: dict[str, Any] | None = None  # approval record the agent presents
    # the scopes of the token that names the user, once verified; None: no user is verified
    scopes: frozenset[str] | None = None
    # what was done within the period of each total, for whoever this call counts for; a total that is not in
    # it cannot be read. None: nobody has looked yet (`Decision.wants_totals`)
    totals: Mapping[str, Decimal] | None = None
    # the call brings the answer to a question of the tool, and was counted when the question came
    answers: bool = False


@dataclass
class SessionState:
    """What the gateway keeps of a session: counters for rate limits and idempotency, and what the
    session has seen."""

    calls: dict[str, list[float]] = field(default_factory=dict)
    idempotency: dict[str, str] = field(default_factory=dict)  # tool:key -> args digest
    taint: dict[str, str] = field(default_factory=dict)  # reads_private | untrusted_input -> first tool
    # tool:key -> what its first try added to the totals: {"until": when it leaves the period, "tries": [...],
    # "in": ...}. A retry is the same work and adds nothing, while `tries` has one that may have done it
    counted: dict[str, dict[str, Any]] = field(default_factory=dict)
    # questions of tools that nobody has answered yet: the call's receipt id -> digest of what it was
    asked: dict[str, str] = field(default_factory=dict)
    # calls whose outcome was open when the agent was answered, and what became of them: receipt id -> note
    later: dict[str, dict[str, Any]] = field(default_factory=dict)


@dataclass
class Decision:
    stage: str  # input | tool | output
    outcome: str
    rule: str | None = None
    reason: str = ""
    target: str | None = None
    text: str | None = None  # input/output text after the decision (redacted or replaced)
    findings: list[dict[str, Any]] = field(default_factory=list)
    approval_request: dict[str, Any] | None = None
    token: str | None = None
    policy: str | None = None  # policy id@digest
    # what the session had seen before this call; None: the policy has no rule about it
    session_taint: list[str] | None = None
    # the fact of the policy that nobody has observed, when that is why: `orders.{order_id}.currency`
    missing: str | None = None
    # what that fact is looked up by, when it is not the call's arguments: `{"id": "ORD-1"}` for the rule of
    # an object, whose record the call may name in a list, or each part of what makes one
    missing_by: dict[str, str] | None = None
    # the call is allowed but for the totals, and `ExecutionContext.totals` did not say what they are
    wants_totals: bool = False
    # what an allowed call adds to each total. Whoever lets it out has to write it down before it goes
    adds: dict[str, Decimal] = field(default_factory=dict)

    @property
    def allowed(self) -> bool:
        return self.outcome in ("ALLOW", "REDACT")

    def attributes(self) -> dict[str, Any]:
        """Span attributes (no raw sensitive values: findings carry masked previews only)."""
        out: dict[str, Any] = {
            "guardrail.stage": self.stage,
            "guardrail.decision": self.outcome,
            "guardrail.policy": self.policy,
        }
        if self.rule:
            out["guardrail.rule"] = self.rule
        if self.reason:
            out["guardrail.reason"] = self.reason
        if self.findings:
            out["guardrail.findings"] = self.findings
        if self.approval_request:
            out["guardrail.approval_binding"] = self.approval_request["binding_digest"]
        if self.session_taint:
            out["guardrail.session_taint"] = self.session_taint
        return out


def _no_id(path: str, args: dict[str, Any]) -> str | None:
    """Why no fact can be looked up under what the call gives as an id, if that is so."""
    for seg in path.split("."):
        name = seg[1:-1] if seg.startswith("{") and seg.endswith("}") else None
        if name and args.get(name) is not None and not _ID.fullmatch(str(args[name])):
            return (
                f"no fact can be looked up under this {name}: an id has 1 to 128 letters, digits, spaces "
                "and - _ . : # @ +"
            )
    return None


def _with_entry(args: Mapping[str, Any], entry: Mapping[str, Any]) -> dict[str, Any]:
    """The arguments and the fields of one entry, each under a name of its own: an entry cannot say which
    order the call is about, nor an argument what the entry is."""
    own = {k: v for k, v in args.items() if not str(k).startswith(ENTRY[1:])}
    return {**own, **{f"{ENTRY[1:]}{k}": v for k, v in entry.items()}}


def place(path: str, args: Mapping[str, Any]) -> list[str] | None:
    """The keys that lead to a fact of this call. None: the call names nothing it could be under."""
    keys = []
    for seg in path.split("."):
        if seg.startswith("{") and seg.endswith("}"):
            val = args.get(seg[1:-1])
            if val is None or not _ID.fullmatch(str(val)):
                return None
            seg = str(val)
        keys.append(seg)
    return keys


def resolve(facts: dict[str, Any], path: str, args: dict[str, Any]) -> tuple[bool, Any]:
    keys = place(path, args)
    if keys is None:
        return False, None
    cur: Any = facts
    for seg in keys:
        if not isinstance(cur, dict) or seg not in cur:
            return False, None
        cur = cur[seg]
    return True, cur


def _in_answer(value: Any, path: list[str]) -> list[Any]:
    """Every value at the path, None for each that is not there. `*` stands for the items of a list;
    of an empty list there are none."""
    if not path:
        return [value]
    if path[0] == "*":
        return [v for x in value for v in _in_answer(x, path[1:])] if isinstance(value, list) else [None]
    return _in_answer(value[path[0]], path[1:]) if isinstance(value, dict) and path[0] in value else [None]


def _exact(v: int | float) -> Decimal:
    n = number(v)
    assert n is not None  # the policy has checked it
    return n


def _amount(how: Counted, t: ToolPolicy, args: Mapping[str, Any]) -> Decimal | None:
    """What one call adds, by its arguments. None: they do not say it, or say something that is no amount."""
    if how.sum is not None:
        arg, _, field_ = how.sum.partition(".")
        values = [args.get(arg)]
        if field_:
            if not isinstance(values[0], list) or not all(isinstance(e, dict) for e in values[0]):
                return None
            values = [e.get(field_) for e in values[0]]
        numbers = [number(v) for v in values]
        known = [n for n in numbers if n is not None and n >= 0]  # one below zero would make room for others
        return sum(known, Decimal(0)) if numbers and len(known) == len(numbers) else None
    found = 0
    for arg in how.entries or ():
        if arg not in args and t.may_be_left_out(arg):
            continue
        v = args.get(arg)
        if isinstance(v, list):
            if not all(map(_single, v)) and not all(isinstance(e, dict) for e in v):
                return None
            found += len(v)
        elif _single(v):
            found += 1
        else:
            return None
    # to a tool, nobody named can mean everybody
    return Decimal(found) if found else None


def _single(v: Any) -> bool:
    """One value that can be known: not null, not a list or an object, not NaN or infinite."""
    if isinstance(v, float):
        return math.isfinite(v)
    return v is not None and not isinstance(v, list | tuple | dict)


def _of_one_kind(known: Any, op: str, value: Any) -> bool:
    """Whether what a record says can be told to be or not to be what the policy names. A record that writes
    "true" where the policy has `true` would otherwise differ from it, and `ne` would let the call go."""
    kinds = {isinstance(v, bool) for v in (value if isinstance(value, list) else [value]) if _single(v)}
    seen = known if isinstance(known, list) and op in ("all_in", "not_all_in") else [known]
    return all(_single(v) and isinstance(v, bool) in kinds for v in seen)


def fits(known: Any, op: str, value: Any) -> bool | None:
    """Whether a condition about a fact alone holds for this fact. None: it cannot be told."""
    if not _of_one_kind(known, op, value) or not _comparable(known, op, value):
        return None
    return _compare(known, op, value)


def _others(left: list[Any], right: list[Any]) -> list[Any]:
    """The entries of `left` that `right` does not have."""
    known = {same_as(v) for v in right if _single(v)}
    return [v for v in left if same_as(v) not in known]


def _comparable(left: Any, op: str, right: Any) -> bool:
    """Whether the comparison has an answer at all: a text is neither above nor below a number, and
    a value that is null or not a number is not known to differ from anything."""
    if left is None and not (right is None or isinstance(right, list) and None in right):
        return False  # a policy may still ask for null itself
    if any(isinstance(v, float) and not math.isfinite(v) for v in (left, right)):
        return False
    if op in ("in", "not_in"):
        return isinstance(right, list)
    if op in ("all_in", "not_all_in"):  # of no entries everything is true, and nothing is known
        return isinstance(right, list) and isinstance(left, list) and bool(left) and all(map(_single, left))
    if op in ("lt", "lte", "gt", "gte"):
        return number(left) is not None and number(right) is not None
    return True


def _compare(left: Any, op: str, right: Any) -> bool:
    if op in ("in", "not_in"):
        inside = isinstance(right, list) and same_as(left) in [same_as(v) for v in right]
        return inside if op == "in" else not inside
    if op in ("all_in", "not_all_in"):
        return bool(_others(left, right)) is (op == "not_all_in")
    if op in ("eq", "ne"):
        return (same_as(left) == same_as(right)) is (op == "eq")
    ln, rn = number(left), number(right)
    if ln is None or rn is None:
        return False
    return {"lt": ln < rn, "lte": ln <= rn, "gt": ln > rn, "gte": ln >= rn}[op]


def approval_status(approval: dict[str, Any], digest: str) -> tuple[str, str, str]:
    """approved | pending | refused, with the code and the reason of a refusal."""
    try:
        try:
            check_consumable(approval, digest)
        except (KeyError, TypeError, ValueError, AttributeError) as bad:
            raise ApprovalError("unreadable", "the approval record cannot be read") from bad
    except ApprovalError as exc:
        now = (
            effective_status(approval["status"], approval.get("expires_at"))
            if exc.code == "not_approved"
            else ""
        )
        if now == "REQUESTED":
            return "pending", exc.code, str(exc)
        return "refused", exc.code, str(exc)
    return "approved", "", ""


class GuardrailEngine:
    def __init__(self, policy: GuardrailPolicy, token_key: IssuerKey | None = None):
        self.policy = policy
        self.token_key = token_key
        self.ref = f"{policy.id}@{policy_digest(policy)}"
        self._validators = {
            name: Draft202012Validator(t.arguments) for name, t in policy.tools.items() if t.arguments
        }
        self._out_validator = Draft202012Validator(policy.output.schema_) if policy.output.schema_ else None
        self._in_validator = Draft202012Validator(policy.input.schema_) if policy.input.schema_ else None

    def _d(self, stage: str, outcome: str, **kw: Any) -> Decision:
        return Decision(stage, outcome, policy=self.ref, **kw)

    # ------------------------------------------------------------------ input

    def check_input(
        self, text: str, *, source: str = "user", structured: dict[str, Any] | None = None
    ) -> Decision:
        c = self.policy.input
        untrusted = source in c.untrusted_sources
        findings: list[dict[str, Any]] = [{"kind": "trust", "source": source, "trusted": not untrusted}]
        if len(text) > c.max_chars:
            return self._d(
                "input", "BLOCK", rule="payload_size", reason=f"input exceeds {c.max_chars} characters"
            )
        if structured is None and self._in_validator is not None and source == "user":
            return self._d(
                "input",
                "BLOCK",
                rule="input_schema",
                reason="the policy has a schema for the structured request and none was given",
            )
        if structured is not None and self._in_validator is not None:
            err = next(iter(self._in_validator.iter_errors(structured)), None)
            if err is not None:
                return self._d(
                    "input", "BLOCK", rule="input_schema", reason=f"{err.json_path}: {err.message}"[:300]
                )
        outcome, rule, reason, out_text = "ALLOW", None, "", text
        if c.injection is not None:
            risk = injection.assess(text)
            if risk.level != "none":
                findings.append({"kind": "prompt_injection_risk", **risk.as_dict()})
            if injection.RISK_RANK[risk.level] >= injection.RISK_RANK[c.injection.min_risk]:
                rule = "prompt_injection_risk"
                reason = (
                    f"{'untrusted ' if untrusted else ''}content contains instruction-override "
                    f"patterns ({', '.join(risk.signals)}); heuristic signal, not a security boundary"
                )
                if c.injection.action != "FLAG":
                    outcome = c.injection.action
        if c.pii is not None and outcome != "BLOCK":
            masked, matches = pii.mask(text, c.pii.detect)
            if matches:
                findings.extend({"kind": "pii", **m.as_dict()} for m in matches)
                if c.pii.action == "BLOCK":
                    return self._d(
                        "input", "BLOCK", rule="pii_input", reason="input contains PII", findings=findings
                    )
                if c.pii.action == "REDACT":
                    out_text = masked
                    if outcome == "ALLOW":
                        outcome, rule, reason = "REDACT", "pii_input", "PII masked before further processing"
        return self._d("input", outcome, rule=rule, reason=reason, text=out_text, findings=findings)

    # ------------------------------------------------------------------ tools

    def _check(
        self, cons: Constraint, args: dict[str, Any], ctx: ExecutionContext, *, left_out: bool
    ) -> tuple[bool | None, str, str | None]:
        """Whether the condition holds, why not, and the fact that is missing. None: it cannot be told,
        which is neither yes nor no. Each caller has to say what that means for it, and it never means
        allowed. `left_out`: the answer for an `if_given` condition whose argument the call does not have."""
        if cons.arg is None:
            return self._check_fact(cons, args, ctx)
        if cons.arg not in args:
            if cons.if_given:
                return left_out, "", None
            return None, f"argument {cons.arg!r} missing", None
        if cons.field is not None:
            return self._check_entries(cons, args, ctx)
        return self._check_one(cons, args[cons.arg], cons.arg, args, ctx)

    def _check_fact(
        self, cons: Constraint, args: dict[str, Any], ctx: ExecutionContext
    ) -> tuple[bool | None, str, str | None]:
        """A condition about a fact alone. The reason does not say what the fact is: the gateway may have read
        a record that the agent has not."""
        assert cons.fact is not None  # the policy has checked it
        if lacking := sorted(a for a in cons.needs if args.get(a) is None):
            return None, f"argument {lacking[0]!r} missing", None
        if bad := _no_id(cons.fact, args):
            return None, bad, None
        ok, known = resolve(ctx.facts, cons.fact, args)
        cannot = f"cannot verify {cons.fact} {cons.op} {cons.value!r}: "
        if not ok or known is None:
            return None, cannot + "fact not observed", None if ok else cons.fact
        if (holds := fits(known, cons.op, cons.value)) is None:
            return None, cannot + "the fact is of another kind than the value", None
        if not holds:
            return False, cons.message or f"{cons.fact} violates {cons.op} {cons.value!r}", None
        return True, "", None

    def _check_entries(
        self, cons: Constraint, args: dict[str, Any], ctx: ExecutionContext
    ) -> tuple[bool | None, str, str | None]:
        """A condition about a field of the entries of a list."""
        assert cons.arg is not None  # the policy has checked it
        entries, name = args[cons.arg], cons.field
        if not isinstance(entries, list) or not entries or not all(isinstance(e, dict) for e in entries):
            return None, f"{cons.arg} has to be a list of objects with at least one in it", None
        if lacking := [i for i, e in enumerate(entries) if name not in e]:
            return None, f"{cons.arg}[{lacking[0]}] has no {name!r}", None
        if cons.total is not None:
            numbers = [number(e[name]) for e in entries]
            if any(n is None or n < 0 for n in numbers):
                # one below zero would hide another that is too large
                return None, f"the total of {cons.arg}.{name} needs numbers that are not below zero", None
            total = format(sum((n for n in numbers if n is not None), Decimal(0)), "f")
            return self._check_one(cons, total, f"the total of {cons.arg}.{name}", args, ctx)
        own = [_with_entry(args, e) for e in entries]
        if cons.fact is not None and ENTRY in cons.fact and cons.op in ("lt", "lte", "gt", "gte"):
            places = [tuple(p) for x in own if (p := place(cons.fact, x)) is not None]
            if len(set(places)) < len(places):
                # each would be compared with the whole of what there is
                return None, f"{cons.arg} names the same entry more than once: put them together", None
        found = [
            self._check_one(cons, e[name], f"{cons.arg}[{i}].{name}", x, ctx)
            for i, (e, x) in enumerate(zip(entries, own, strict=True))
        ]
        decides = cons.some is not None  # one that holds decides `some`, one that does not `every`
        first = next((f for f in found if f[0] is decides), None)
        return first or next((f for f in found if f[0] is None), found[0])

    def _check_one(
        self, cons: Constraint, left: Any, name: str, args: dict[str, Any], ctx: ExecutionContext
    ) -> tuple[bool | None, str, str | None]:
        """One value against the condition; `name` is what a reason calls it."""
        if cons.fact is not None:
            ok, right = resolve(ctx.facts, cons.fact, args)
            if not ok and (bad := _no_id(cons.fact, args)):
                return None, bad, None
            if not ok or right is None:
                why = f"cannot verify {name} {cons.op} {cons.fact}: fact not observed"
                return None, why, None if ok else cons.fact
        else:
            right = cons.value
        each = cons.op in ("all_in", "not_all_in")
        if not _comparable(left, cons.op, right):
            why = "not comparable"
            if each and isinstance(right, list):
                why = f"{name} has to be a list of values with at least one in it"
            return None, f"cannot verify {name} {cons.op} {cons.fact or right!r}: {why}", None
        if not _compare(left, cons.op, right):
            why = f"{name}={left!r} violates {cons.op} {right!r}"
            if each:  # says which ones, and not who else is known
                new = ", ".join(repr(v) for v in _others(left, right)[:5])
                found = f"{new} not" if new else "every entry"
                why = f"{name}: {found} in {cons.fact or 'the list of the policy'}"
            why = cons.message or why
            return False, why, None
        return True, "", None

    def _asks(
        self, t: ToolPolicy, args: dict[str, Any], ctx: ExecutionContext
    ) -> tuple[bool, tuple[bool | None, str, str | None] | None]:
        """Whether the tool's approval rule asks a person, or may have to, and then what cannot be told."""
        if t.approval is None:
            return False, None
        needed = [self._check(c, args, ctx, left_out=False) for c in t.approval.when]
        either = [self._check(c, args, ctx, left_out=False) for c in t.approval.when_any]
        # one condition that does not hold is enough to need no approval, whatever the others are
        if any(holds is False for holds, _, _ in needed):
            return False, None
        if either and all(holds is False for holds, _, _ in either):
            return False, None
        if not any(holds for holds, _, _ in either):  # one that holds is enough, whatever the others are
            needed += either
        return True, next((x for x in needed if x[0] is None), None)

    def saw(self, tool: str, state: SessionState) -> None:
        """Remembers what a call that went out brings into the session. It counts from when the call
        is let out, not from its answer: one that never came back may have been read all the same."""
        t = self.policy.tools.get(tool)
        for label in TAINTS:
            if t is not None and label in (t.labels or []):
                state.taint.setdefault(label, tool)

    def check_tool(
        self, tool: str, args: dict[str, Any], ctx: ExecutionContext, state: SessionState | None = None
    ) -> Decision:
        before = sorted(state.taint) if state is not None and self.policy.session_risk else None
        d = self._check_tool(tool, args, ctx, state)
        d.session_taint = before
        if d.outcome == "ALLOW" and state is not None:
            self.saw(tool, state)
        return d

    def check_answer(self, tool: str, answer: Any, ctx: ExecutionContext) -> Decision:
        """Whether the agent may have what the tool answered. `ctx` is the one the call was allowed with:
        an answer must not decide who is asking. Not for a tool that failed: it returned no record."""
        t = self.policy.tools.get(tool)
        rule = t.answer if t is not None else None
        if rule is None:
            return self._d("tool", "ALLOW", target=tool)
        checks: list[tuple[str, str, Any]] = []
        if rule.tenant is not None:
            tenant = None if ctx.tenant in ("", UNKNOWN_TENANT) else ctx.tenant
            checks.append(("answer_tenant", rule.tenant.field, tenant))
        if rule.ownership is not None:
            who = ctx.principal.get(rule.ownership.principal)
            checks.append(("answer_ownership", rule.ownership.field, who))
        for name, path, mine in checks:
            theirs = _in_answer(answer, path.split("."))
            if mine in (None, "") or None in theirs:
                why = "it is not established whose record the answer is, or who is asking"
            elif any(str(x) != str(mine) for x in theirs):
                why = "the answer is a record of somebody else"
            else:
                continue
            return self._d("tool", "BLOCK", rule=name, target=tool, reason=f"{why}: not passed on")
        return self._d("tool", "ALLOW", target=tool)

    def _stopped_by_session(self, t: ToolPolicy) -> bool:
        """Whether the tool does what a session with private data and outside content may not."""
        risk = self.policy.session_risk
        return risk is not None and bool(set(risk.stops) & set(t.labels or []))

    def adds(self, tool: str, args: Mapping[str, Any]) -> dict[str, Decimal | None]:
        """What the call adds to each total its tool counts in. None: that cannot be told."""
        of = ((name, total.of.get(tool)) for name, total in self.policy.totals.items())
        return {
            name: Decimal(1) if how == "calls" else _amount(how, self.policy.tools[tool], args)
            for name, how in of
            if how is not None
        }

    def counted_before(self, tool: str, args: Mapping[str, Any], state: SessionState) -> bool:
        """Whether this is another try of a call that is in the totals already."""
        rule = self.policy.tools[tool].idempotency
        if rule is None or not self.is_retry(tool, args, state):
            return False
        c = state.counted.get(f"{tool}:{args.get(rule.key_arg)}")
        return c is not None and bool(c["tries"]) and time.time() < c["until"]

    def _check_totals(
        self, tool: str, adds: dict[str, Decimal | None], ctx: ExecutionContext
    ) -> tuple[Decision | None, tuple[str, str] | None]:
        """The refusal, or the total that a person has to let it go over, and why."""
        ask = None
        for name, more in adds.items():
            if more == 0:
                continue
            total = self.policy.totals[name]
            refused = partial(self._d, "tool", "BLOCK", rule=f"total:{name}", target=tool)
            if more is None:
                return refused(reason="cannot tell how much this call adds to it"), None
            if total.each is not None and ctx.principal.get(total.each) in (None, ""):
                return refused(reason=f"it is not established whose it is ({total.each})"), None
            if ctx.totals is None:
                why = "nobody has looked up what was done before"
                return refused(reason=why, wants_totals=True), None
            if (done := ctx.totals.get(name)) is None:
                return refused(reason="what was done before cannot be read"), None
            if done + more > _exact(total.max):
                whose = "for this one" if total.each else "for all sessions of the agent together"
                why = f"at most {total.max} within the last {total.per}, {whose}, and this call goes over it"
                if total.action == "BLOCK":
                    return refused(reason=why), None
                ask = ask or (name, why)
        return None, ask

    def is_retry(self, tool: str, args: Mapping[str, Any], state: SessionState) -> bool:
        """Whether the session was allowed this very call before, under the same idempotency key."""
        t = self.policy.tools.get(tool)
        if t is None or t.idempotency is None:
            return False
        seen = state.idempotency.get(f"{tool}:{args.get(t.idempotency.key_arg)}")
        return seen is not None and seen == args_digest(dict(args))

    def arguments_valid(self, tool: str, args: dict[str, Any]) -> bool:
        validator = self._validators.get(tool)
        return validator is None or validator.is_valid(args)

    def risky(self, tool: str, state: SessionState) -> bool:
        """Whether this call would be the third thing of a session that did the other two."""
        t = self.policy.tools[tool]
        return self._stopped_by_session(t) and all(label in state.taint for label in TAINTS)

    def approval_request(
        self, tool: str, args: dict[str, Any], ctx: ExecutionContext, *, risky: bool
    ) -> dict[str, Any]:
        """What a person is asked to approve, and the digest that binds the answer to it."""
        rule = self.policy.tools[tool].approval
        if risky:  # whatever is sent, a person has seen all of it; only the approval names itself
            own = (ctx.approval or {}).get("id")
            params = {k: v for k, v in args.items() if own is None or v != own}
        else:
            params = {b: args[b] for b in rule.bind if b in args} if rule else {}
        request: dict[str, Any] = {
            "action": (rule.action if rule else None) or tool,
            "actor": ctx.principal.get(rule.principal if rule else "customer_id", "anonymous"),
            "tenant": ctx.tenant,
            "execution": ctx.session,
            "params": params,
        }
        request["binding_digest"] = binding_digest(**request)
        return request

    def _check_whose(
        self, tool: str, t: ToolPolicy, args: dict[str, Any], ctx: ExecutionContext
    ) -> Decision | None:
        """The refusal, unless every record that the call names is known to be the caller's: by the tool's own
        rules, and by those of the objects it touches."""
        refused = partial(self._d, "tool", "BLOCK", target=tool)
        named: dict[tuple[Any, ...], list[dict[str, str]]] = {}
        bound = self.policy.bound(tool)
        if self.policy.objects:
            if why := self.policy.not_said(tool, names_in(args)):
                return refused(rule="touches", reason=f"{why}: nobody can say whose it is")
            named = {(b.object, b.parts): b.records(args) for b in bound}
            if len({tuple(one.values()) for found in named.values() for one in found}) > MOST_RECORDS:
                return refused(rule="touches", reason=f"one call may name {MOST_RECORDS} records at most")
        for kind in RULES_OF:
            check = self._check_tenant if kind == "tenant" else self._check_owner
            own: TenantRule | OwnershipRule | None = getattr(t, kind)
            if own is not None and (d := check(own, args, ctx, refused)) is not None:
                return d
            for b in (b for b in bound if b.kind == kind):
                if not (records := named[b.object, b.parts]):
                    rule = "tenant_boundary" if kind == "tenant" else "authorization"
                    return refused(rule=rule, reason=f"{b.arg} does not say which {b.object} it is")
                for i, one in enumerate(records):
                    if (d := check(b.rule, one, ctx, refused)) is None:
                        continue
                    if len(records) > 1:  # which one, or the agent could only try them one by one
                        d.reason = f"{b.arg}, number {i + 1} of {len(records)}: {d.reason}"
                    if d.missing is not None:
                        d.missing_by = one
                    return d
        return None

    @staticmethod
    def _check_tenant(
        rule: TenantRule | OwnershipRule, by: dict[str, Any], ctx: ExecutionContext, refused: Any
    ) -> Decision | None:
        seen, owner = resolve(ctx.facts, rule.fact, by)
        ok = seen and owner is not None and ctx.tenant not in ("", UNKNOWN_TENANT)
        if ok and str(owner) == ctx.tenant:
            return None
        bad = _no_id(rule.fact, by)
        why = bad or "tenant of the resource or of the caller is not established"
        d: Decision = refused(
            rule="tenant_boundary",
            reason="resource belongs to another tenant" if ok else why,
            missing=None if seen or bad else rule.fact,
        )
        return d

    @staticmethod
    def _check_owner(
        rule: TenantRule | OwnershipRule, by: dict[str, Any], ctx: ExecutionContext, refused: Any
    ) -> Decision | None:
        assert isinstance(rule, OwnershipRule)
        seen, owner = resolve(ctx.facts, rule.fact, by)
        who = ctx.principal.get(rule.principal)
        if seen and owner is not None and who is not None and str(owner) == str(who):
            return None
        bad = _no_id(rule.fact, by)
        why = "resource does not belong to the authenticated principal"
        if not seen or owner is None:
            why = bad or "ownership is not established from the system of record"
        d: Decision = refused(rule="authorization", reason=why, missing=None if seen or bad else rule.fact)
        return d

    def _check_tool(
        self, tool: str, args: dict[str, Any], ctx: ExecutionContext, state: SessionState | None
    ) -> Decision:
        t = self.policy.tools.get(tool)
        if t is None:
            return self._d(
                "tool",
                self.policy.default_tool_action,
                rule="tool_allowlist",
                target=tool,
                reason=f"tool {tool!r} is not on the allowlist",
            )
        if (t.subject == "verified" or t.scopes) and ctx.scopes is None:
            return self._d(
                "tool",
                "BLOCK",
                rule="subject_required",
                target=tool,
                reason="the call does not say who it is for with a token that verifies",
            )
        if lacking := sorted(set(t.scopes) - (ctx.scopes or frozenset())):
            return self._d(
                "tool",
                "BLOCK",
                rule="scope_missing",
                target=tool,
                reason=f"the user's token does not allow {', '.join(lacking)}",
            )
        if t.authentication == "required" and not ctx.authenticated:
            return self._d(
                "tool", "BLOCK", rule="authentication", target=tool, reason="caller is not authenticated"
            )
        validator = self._validators.get(tool)
        if validator is not None:
            err = next(iter(validator.iter_errors(args)), None)
            if err is not None:
                return self._d(
                    "tool",
                    "BLOCK",
                    rule="argument_schema",
                    target=tool,
                    reason=f"{err.json_path}: {err.message}"[:300],
                )
        if (not_theirs := self._check_whose(tool, t, args, ctx)) is not None:
            return not_theirs
        for cons in t.constraints:
            holds, why, fact = self._check(cons, args, ctx, left_out=True)
            if not holds:
                return self._d(
                    "tool",
                    "BLOCK",
                    rule=f"business_constraint:{cons.about}",
                    target=tool,
                    reason=why,
                    missing=fact,
                )
        if state is None:
            if t.idempotency is not None or t.rate_limit is not None or self._stopped_by_session(t):
                return self._d(
                    "tool",
                    "BLOCK",
                    rule="session_state",
                    target=tool,
                    reason="the earlier calls of this session are not known, and the policy limits them",
                )
            state = SessionState()
        digest = args_digest(args)
        retry = False
        if t.idempotency is not None:
            key = args.get(t.idempotency.key_arg)
            if not key or key != key:  # not a number is no key either: it differs from itself
                return self._d(
                    "tool",
                    "BLOCK",
                    rule="idempotency",
                    target=tool,
                    reason=f"{t.idempotency.key_arg} is required",
                )
            seen = state.idempotency.get(f"{tool}:{key}")
            if seen is not None and seen != digest:
                return self._d(
                    "tool",
                    "BLOCK",
                    rule="idempotency",
                    target=tool,
                    reason="idempotency key reused with different arguments",
                )
            retry = seen == digest
        counted = retry or ctx.answers
        if t.rate_limit is not None and not counted:
            now = time.time()
            calls = state.calls.get(tool, [])
            window = [c for c in calls if t.rate_limit.per == "session" or now - c < 60]
            if len(window) >= t.rate_limit.max:
                return self._d(
                    "tool",
                    "BLOCK",
                    rule="rate_limit",
                    target=tool,
                    reason=f"at most {t.rate_limit.max} call(s) per {t.rate_limit.per}",
                )
        adds = {} if self.counted_before(tool, args, state) else self.adds(tool, args)
        stopped, over = self._check_totals(tool, adds, ctx)
        if stopped is not None:
            return stopped
        for cons in t.escalate_when:
            holds, why, fact = self._check(cons, args, ctx, left_out=False)
            if holds is None:
                return self._d(
                    "tool",
                    "BLOCK",
                    rule=f"escalate:{cons.about}",
                    target=tool,
                    reason=f"cannot tell whether a human has to decide: {why}",
                    missing=fact,
                )
            if holds:
                return self._d(
                    "tool",
                    "ESCALATE",
                    rule=f"escalate:{cons.about}",
                    target=tool,
                    reason=cons.message or "action needs a human decision",
                )
        risky = self.risky(tool, state)
        why_risky = ""
        if risky:
            why_risky = (
                f"this session read private data ({state.taint['reads_private']}) and saw content from "
                f"outside ({state.taint['untrusted_input']})"
            )
            if self.policy.session_risk is None or self.policy.session_risk.action != "REQUIRE_APPROVAL":
                return self._d("tool", "BLOCK", rule="session_risk", target=tool, reason=why_risky)
        approval_id = None
        asked, unknown = self._asks(t, args, ctx)
        whole = risky or over is not None  # a person sees all of the call, whatever the tool's rule binds
        if whole or asked:
            if unknown is not None:
                return self._d(
                    "tool",
                    "BLOCK",
                    rule="approval",
                    target=tool,
                    reason=f"cannot tell whether an approval is needed: {unknown[1]}",
                    missing=unknown[2],
                )
            missing = t.approval.missing(args) if asked and t.approval else []
            if missing:
                return self._d(
                    "tool",
                    "BLOCK",
                    rule="approval",
                    target=tool,
                    reason=f"cannot bind approval: {missing} missing",
                )
            request = self.approval_request(tool, args, ctx, risky=whole)
            if ctx.approval is None:
                return self._d(
                    "tool",
                    "REQUIRE_APPROVAL",
                    rule="session_risk" if risky else f"total:{over[0]}" if over else "approval",
                    target=tool,
                    reason=f"{why_risky}: a person has to approve what it sends or changes"
                    if risky
                    else f"{over[1]}: a person has to approve it"
                    if over
                    else "this action requires an approval bound to its parameters",
                    approval_request=request,
                )
            status, code, why_not = approval_status(ctx.approval, request["binding_digest"])
            if status == "pending":
                return self._d(
                    "tool",
                    "REQUIRE_APPROVAL",
                    rule="approval",
                    target=tool,
                    reason="approval is still pending",
                    approval_request=request,
                )
            if status != "approved":
                return self._d(
                    "tool",
                    "BLOCK",
                    rule=f"approval:{code}",
                    target=tool,
                    reason=why_not,
                    approval_request=request,
                )
            approval_id = ctx.approval.get("id")
        token = None
        if t.critical and self.token_key is not None:
            token = issue(self.token_key, tool=tool, args=args, session=ctx.session, approval_id=approval_id)
        if not counted:
            state.calls.setdefault(tool, []).append(time.time())
        if t.idempotency is not None:
            state.idempotency[f"{tool}:{args[t.idempotency.key_arg]}"] = digest
        return self._d(
            "tool",
            "ALLOW",
            target=tool,
            token=token,
            reason="idempotent retry of an allowed call" if retry else "",
            adds={name: n for name, n in adds.items() if n},
        )

    # ------------------------------------------------------------------ output

    def check_output(self, text: str, *, structured: dict[str, Any] | None = None) -> Decision:
        c = self.policy.output
        if len(text) > c.max_chars:
            return self._d(
                "output",
                "BLOCK",
                rule="output_size",
                reason=f"output exceeds {c.max_chars} characters",
                text=c.safe_message,
            )
        if self._out_validator is not None:
            if structured is None:
                return self._d(
                    "output",
                    "BLOCK",
                    rule="output_schema",
                    reason="the policy has a schema for the structured answer and none was given",
                    text=c.safe_message,
                )
            err = next(iter(self._out_validator.iter_errors(structured)), None)
            if err is not None:
                return self._d(
                    "output",
                    "BLOCK",
                    rule="output_schema",
                    reason=f"{err.json_path}: {err.message}"[:300],
                    text=c.safe_message,
                )
        if c.safe_errors and _INTERNAL_ERROR.search(text):
            return self._d(
                "output",
                "REDACT",
                rule="safe_error_handling",
                reason="internal error details replaced",
                text=c.safe_message,
            )
        folded = text.casefold()
        for fp in c.forbidden_phrases:
            if fp.phrase.casefold() in folded:
                return self._d(
                    "output",
                    "BLOCK",
                    rule=f"forbidden:{fp.label}",
                    reason=f"output contains {fp.label}",
                    text=c.safe_message,
                )
        if c.pii is not None:
            masked, matches = pii.mask(text, c.pii.detect)
            if matches:
                findings = [{"kind": "pii", **m.as_dict()} for m in matches]
                if c.pii.action == "BLOCK":
                    return self._d(
                        "output",
                        "BLOCK",
                        rule="pii_output",
                        reason="output contains PII",
                        text=c.safe_message,
                        findings=findings,
                    )
                if c.pii.action == "REDACT":
                    return self._d(
                        "output",
                        "REDACT",
                        rule="pii_output",
                        reason="PII masked in output",
                        text=masked,
                        findings=findings,
                    )
                return self._d(
                    "output",
                    "ALLOW",
                    rule="pii_output",
                    reason="PII present (allowed by policy)",
                    text=text,
                    findings=findings,
                )
        return self._d("output", "ALLOW", text=text)
