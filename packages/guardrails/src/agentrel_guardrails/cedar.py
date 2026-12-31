"""The tool rules of a guardrail policy, written in Cedar (ADR-0034, stage 3).

Cedar answers permit or deny. Three things follow from how it does that:

- **A policy that raises an error is skipped.** A `forbid` that meets a missing value is then no
  `forbid` at all, and the call goes through. So the only `permit` of a tool carries every condition of
  it: an error, a missing value or a value Cedar cannot hold ends in a deny. The `forbid` policies here
  never protect anything. They say what else a deny means.
- **There are two answers, and the engine has more.** A deny is a BLOCK, unless the policy that Cedar
  names as the reason carries `@outcome("ESCALATE")` or `@outcome("REQUIRE_APPROVAL")` (`outcome`).
- **Cedar knows only what the request says.** `request` writes it: the facts already looked up, the
  schema already checked, the calls already counted, the approval already compared with the call.

A policy that Cedar cannot express is refused with a `CedarError` that names the place. It is never
exported without the rule."""

import re
import time
from decimal import Decimal
from typing import Any

from agentrel_guardrails.engine import (
    UNKNOWN_TENANT,
    ExecutionContext,
    GuardrailEngine,
    SessionState,
    approval_status,
    resolve,
)
from agentrel_guardrails.policy import (
    TAINTS,
    Constraint,
    GuardrailPolicy,
    ToolPolicy,
    names_in,
    policy_digest,
)
from agentrel_guardrails.tokens import args_digest
from agentrel_guardrails.values import number, same_as


class CedarError(ValueError):
    """The policy says something that Cedar has no way to say."""


_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_RESERVED = {"true", "false", "if", "then", "else", "in", "is", "like", "has", "__cedar"}
_ORDER = {
    "lt": "lessThan",
    "lte": "lessThanOrEqual",
    "gt": "greaterThan",
    "gte": "greaterThanOrEqual",
}
_LARGEST = Decimal(2**63 - 1).scaleb(-4)  # a Cedar decimal is a 64-bit integer of ten-thousandths


def _text(s: str) -> str:
    """A Cedar string literal. A name from a policy file must not be able to end it."""
    out = []
    for c in s:
        if c in '"\\':
            out.append("\\" + c)
        elif c.isprintable():
            out.append(c)
        else:
            out.append(f"\\u{{{ord(c):x}}}")
    return '"' + "".join(out) + '"'


def _get(record: str, name: str) -> str:
    plain = _IDENT.fullmatch(name) and name not in _RESERVED
    return f"{record}.{name}" if plain else f"{record}[{_text(name)}]"


def _has(record: str, name: str) -> str:
    return f"{record} has {_text(name)}"


def _decimal(v: Any) -> str | None:
    """A number as Cedar holds it: four decimal places. None: not a number, or not without loss."""
    n = number(v)
    if n is None or abs(n) > _LARGEST or n != n.quantize(Decimal("0.0001")):
        return None
    return format(n.quantize(Decimal("0.0001")), "f")


def _all(parts: list[str]) -> str:
    return " && ".join(parts) if parts else "true"


# ---------------------------------------------------------------------- conditions


def _literal(v: Any, where: str) -> str:
    if v is None:
        raise CedarError(f"{where}: Cedar has no null")
    same = same_as(v)
    if isinstance(v, bool):
        return "true" if v else "false"
    if not isinstance(same, str):
        raise CedarError(f"{where}: Cedar cannot compare with {v!r}")
    return _text(same)


def _condition(c: Constraint, where: str, *, left_out: bool = False) -> tuple[str, str]:
    """When the condition is known to hold, and when it is known not to. Both are false when it
    cannot be told, as in the engine. `left_out`: what an `if_given` condition says without its argument."""
    if c.field is not None:
        raise CedarError(f"{where}: Cedar cannot look into the entries of a list ({c.arg}.{c.field})")
    yes, no = _compared(c, where)
    if c.if_given:
        absent = f"!({_has('context.args', c.about)})"
        return (f"({absent} || ({yes}))", no) if left_out else (yes, f"({absent} || ({no}))")
    return yes, no


def _of_one_kind(c: Constraint, left: str, each: bool) -> str:
    """Of a condition about a fact alone: a text is not known to differ from `true`, nor is an empty list."""
    kinds = {isinstance(v, bool) for v in (c.value if isinstance(c.value, list) else [c.value])}
    both, bools = len(kinds) == 2, "[true, false]"
    if not each:
        is_bool = f"{bools}.contains({left}.value)"
        return "true" if both else is_bool if True in kinds else f"!({is_bool})"
    some = f"!({left}.list.isEmpty())"
    if both:
        return some
    only = f"{bools}.containsAll({left}.list)" if True in kinds else f"!({bools}.containsAny({left}.list))"
    return f"{some} && {only}"


def _compared(c: Constraint, where: str) -> tuple[str, str]:
    # what is compared: an argument with a value or a fact, or without `arg` a fact with a value
    record, name = ("context.args", c.arg) if c.arg is not None else ("context.facts", c.about)
    left, known = _get(record, name), [_has(record, name)]
    fact = None
    if c.arg is not None and c.fact is not None:
        fact = _get("context.facts", c.fact)
        known.append(_has("context.facts", c.fact))
    if c.op in _ORDER:
        known.append(f"{left} has number")
        if fact is not None:
            known.append(f"{fact} has number")
            right = f"{fact}.number"
        elif number(c.value) is None:
            return "false", "false"  # nothing is above or below a text
        elif (written := _decimal(c.value)) is None:
            raise CedarError(f"{where}: Cedar holds four decimal places, not {c.value!r}")
        else:
            right = f'decimal("{written}")'
        holds = f"{left}.number.{_ORDER[c.op]}({right})"
    else:
        each = c.op in ("all_in", "not_all_in")
        known.append(f"{left} has {'list' if each else 'value'}")
        if c.arg is None and (kind := _of_one_kind(c, left, each)) != "true":
            known.append(kind)
        if each or c.op in ("in", "not_in"):
            if fact is not None:
                known.append(f"{fact} has list")
                right = f"{fact}.list"
            else:
                right = "[" + ", ".join(_literal(v, where) for v in c.value) + "]"
            holds = f"{right}.containsAll({left}.list)" if each else f"{right}.contains({left}.value)"
        else:
            if fact is not None:
                known.append(f"{fact} has value")
                right = f"{fact}.value"
            else:
                right = _literal(c.value, where)
            holds = f"{left}.value == {right}"
    if c.op in ("ne", "not_in", "not_all_in"):
        return _all([*known, f"!({holds})"]), _all([*known, holds])
    return _all([*known, holds]), _all([*known, f"!({holds})"])


def _escalates(conditions: list[tuple[str, str]]) -> str:
    """The first condition that holds, if everything before it is known not to."""
    (yes, no), rest = conditions[0], conditions[1:]
    return f"({yes}) || ({no} && ({_escalates(rest)}))" if rest else yes


# -------------------------------------------------------------------------- policy


def _whose(name: str, policy: GuardrailPolicy) -> list[tuple[str, str, str | None]]:
    """The rules about whose record it is, of the tool and of the objects it touches: which one, its fact, and
    the key of the principal."""
    t = policy.tools[name]
    out: list[tuple[str, str, str | None]] = []
    if t.tenant is not None:
        out.append(("tenant", t.tenant.fact, None))
    if t.ownership is not None:
        out.append(("ownership", t.ownership.fact, t.ownership.principal))
    for b in policy.bound(name):
        if any("." in path for _, path in b.parts):
            raise CedarError(f"tools.{name}.touches: Cedar cannot look into the entries of a list ({b.arg})")
        out.append((b.kind, b.fact, getattr(b.rule, "principal", None)))
    return sorted(out, key=lambda r: r[0] != "tenant")  # in the order of the engine


def _tool(name: str, t: ToolPolicy, policy: GuardrailPolicy) -> list[str]:
    where = f"tools.{name}"
    base: list[tuple[str, str]] = []
    if t.subject == "verified" or t.scopes:
        base.append(("a verified token names the user", "context has scopes"))
    if t.scopes:
        wanted = ", ".join(_text(s) for s in sorted(set(t.scopes)))
        base.append(("and allows this", f"context.scopes.containsAll([{wanted}])"))
    if t.authentication == "required":
        base.append(("authentication", "context.authenticated"))
    if t.arguments:
        base.append(("the arguments fit the tool's JSON schema", "context.arguments_valid"))
    if policy.objects:
        base.append(("the arguments that name an object are those the policy knows", "context.objects_said"))
    for kind, f, who in _whose(name, policy):
        if who is None:
            unknown = f'context.tenant != "" && context.tenant != "{UNKNOWN_TENANT}"'
            base.append(
                (
                    "tenant boundary",
                    f"{unknown} && {_has('context.facts', f)} && "
                    f"{_get('context.facts', f)}.text == context.tenant",
                )
            )
            continue
        base.append(
            (
                kind,
                f"{_has('context.principal', who)} && {_has('context.facts', f)} && "
                f"{_get('context.facts', f)}.text == {_get('context.principal', who)}",
            )
        )
    for i, c in enumerate(t.constraints):
        holds = _condition(c, f"{where}.constraints[{i}]", left_out=True)[0]
        base.append((f"constraint on {c.about}", holds))
    risk = policy.session_risk
    stops = risk is not None and bool(set(risk.stops) & set(t.labels or []))
    if stops or t.idempotency is not None or t.rate_limit is not None:
        base.append(("the session's earlier calls are known", "context has session"))
    if t.idempotency is not None:
        base.append(("idempotency", '["new", "retry"].contains(context.session.key)'))
    if t.rate_limit is not None:
        few = f"context.session.calls < {t.rate_limit.max}"
        if t.idempotency is not None:
            few = f'context.session.key == "retry" || {few}'
        base.append((f"rate limit per {t.rate_limit.per}", few))
    for total_name, total in policy.totals.items():
        if name not in total.of:
            continue
        if total.action != "BLOCK":
            raise CedarError(
                f"totals.{total_name}: only a total with the action BLOCK can be written in Cedar"
            )
        if (most := _decimal(total.max)) is None:
            raise CedarError(f"totals.{total_name}: Cedar holds four decimal places, not {total.max!r}")
        with_it = _get("context.totals", total_name)
        base.append(
            (
                f"total {total_name} within the last {total.per}",
                f'{_has("context.totals", total_name)} && {with_it}.lessThanOrEqual(decimal("{most}"))',
            )
        )

    escalations = [_condition(c, f"{where}.escalate_when[{i}]") for i, c in enumerate(t.escalate_when)]
    calm = [("nothing asks for a human decision", no) for _, no in escalations]

    risky = "context.session.saw.containsAll([" + ", ".join(_text(x) for x in TAINTS) + "])"
    approvable = risk is not None and risk.action == "REQUIRE_APPROVAL"
    if stops and not approvable:
        calm.append(("the session did not read private data and see outside content", f"!{risky}"))
    approved = 'context.approval == "approved"'
    # `needs`: a person has to approve. `done`: nobody has to, or somebody did.
    needs, done = risky, f"!{risky} || {approved}"  # as it is when only the session asks
    if t.approval is not None:
        when = [_condition(c, f"{where}.approval.when[{i}]") for i, c in enumerate(t.approval.when)]
        some = [_condition(c, f"{where}.approval.when_any[{i}]") for i, c in enumerate(t.approval.when_any)]
        either = ["(" + " || ".join(f"({yes})" for yes, _ in some) + ")"] if some else []
        bound = [_has("context.args", b) for b in t.approval.missing({})]
        needs = _all([yes for yes, _ in when] + either + bound)
        done = f"({needs} && {approved})"
        # one condition of `when` that is known not to hold, or all of `when_any`, and the rule does not ask
        calls_off = [f"({no})" for _, no in when] + ([f"({_all([no for _, no in some])})"] if some else [])
        if calls_off:
            free = " || ".join(calls_off)
            if stops and approvable:
                needs = f"(({free}) && {risky}) || ({needs})"
                free = f"(({free}) && (!{risky} || {approved}))"
            done = f"{free} || {done}"
    can_ask = t.approval is not None or (stops and approvable)

    def write(effect: str, suffix: str, rules: list[tuple[str, str]], outcome: str | None = None) -> str:
        lines = [f"@id({_text(f'{name}#{suffix}')})"]
        if outcome:
            lines.append(f'@outcome("{outcome}")')
        lines.append(f"{effect}(principal, action == Action::{_text(name)}, resource)")
        if not rules:
            return "\n".join(lines) + ";"
        lines.append("when {")
        for i, (why, rule) in enumerate(rules):
            lines.append("  // " + "".join(ch if ch.isprintable() else " " for ch in why))
            lines.append(
                "  " + (f"({rule})" if " || " in rule else rule) + (" &&" if i < len(rules) - 1 else "")
            )
        return "\n".join([*lines, "};"])

    out = [
        write(
            "permit",
            "allow",
            [*base, *calm, *([("no approval needed, or it is given", done)] if can_ask else [])],
        )
    ]
    if escalations:
        rules = [*base, ("a human has to decide", _escalates(escalations))]
        out.append(write("forbid", "escalate", rules, "ESCALATE"))
    if can_ask:
        waiting = f'({needs}) && ["none", "pending"].contains(context.approval)'
        rules = [*base, *calm, ("an approval is needed and not there", waiting)]
        out.append(write("forbid", "approval", rules, "REQUIRE_APPROVAL"))
    return out


HEADER = """\
// Tool rules of the guardrail policy {ref}
// written by `agentrel policy export --cedar`. Change the YAML, not this file.
//
// Cedar skips a policy that raises an error, so each `permit` carries every condition of its tool, and
// what is missing is denied. A deny is a BLOCK, unless a policy named in the reasons carries @outcome.
//
// The request (agentrel_guardrails.cedar.request writes it) has action Action::"<tool>" and a context:
//   authenticated    Bool
//   scopes           Set<String>, only when a verified token names the user
//   tenant           String
//   principal        who the call is for, e.g. customer_id
//   arguments_valid  Bool: the arguments fit the tool's JSON schema
//   objects_said     Bool, only when the policy has `objects`: each argument that names one is in `touches`,
//                    and there is an id in it
//   args             name -> value (text; a number as plain digits, "5" for 5.0), number (decimal)
//   facts            path as written in the policy -> text, value, number, list
//   session          saw, calls (in the rate limit's window), key (none | new | retry | reused)
//   totals           what was done within each total's period, with this call; 0 for one that adds nothing
//   approval         none | pending | approved | refused, for exactly this call
//
// Not here: input and output controls, the capability token a critical tool's backend checks, and the
// `answer` rules, which look at what a tool returned: whoever calls it has to check that afterwards."""


def export(policy: GuardrailPolicy) -> str:
    """The policy's tool rules as a Cedar policy set."""
    out = [HEADER.format(ref=f"{policy.id}@{policy_digest(policy)}")]
    if policy.default_tool_action == "ESCALATE":
        listed = ", ".join(f"Action::{_text(name)}" for name in policy.tools)
        out.append(
            '@id("#unlisted")\n@outcome("ESCALATE")\n'
            f"forbid(principal, action, resource)\nunless {{ action in [{listed}] }};"
        )
    for name, t in policy.tools.items():
        out.extend(_tool(name, t, policy))
    return "\n\n".join(out) + "\n"


def outcome(allowed: bool, reasons: list[str]) -> str:
    """What the engine calls Cedar's answer, from the `@id` of each policy that Cedar gives as a
    reason."""
    if allowed:
        return "ALLOW"
    if any(r == "#unlisted" or r.endswith("#escalate") for r in reasons):
        return "ESCALATE"
    return "REQUIRE_APPROVAL" if any(r.endswith("#approval") for r in reasons) else "BLOCK"


# ------------------------------------------------------------------------- request


def _value(v: Any) -> dict[str, Any]:
    """What Cedar can hold of a value. What it cannot is left out, and a rule that needs it denies."""
    out: dict[str, Any] = {}
    same = same_as(v)
    if isinstance(v, bool):
        out["value"] = v
    elif isinstance(same, str):
        out["value"] = same
    if (written := _decimal(v)) is not None:
        out["number"] = {"__extn": {"fn": "decimal", "arg": written}}
    return out


def _list(v: Any) -> dict[str, Any]:
    if isinstance(v, list):
        parts = [_value(x) for x in v]
        if all("value" in p for p in parts):  # half a list would miss what it forbids
            return {"list": [p["value"] for p in parts]}
    return {}


def _arg(v: Any) -> dict[str, Any]:
    # an empty list is left out: Cedar finds all of nothing in any list
    return {**_value(v), **(_list(v) if v else {})}


def _fact(v: Any) -> dict[str, Any]:
    return {"text": str(v), **_value(v), **_list(v)}


def _totals(
    engine: GuardrailEngine,
    tool: str,
    args: dict[str, Any],
    ctx: ExecutionContext,
    state: SessionState | None,
) -> dict[str, Any]:
    """What cannot be told is left out, and the rule then denies."""
    out = {}
    before = tool in engine.policy.tools and state is not None and engine.counted_before(tool, args, state)
    for name, more in engine.adds(tool, args).items():
        each, done = engine.policy.totals[name].each, (ctx.totals or {}).get(name)
        if before or more == 0:
            with_it = Decimal(0)
        elif more is None or done is None or (each and ctx.principal.get(each) in (None, "")):
            continue
        else:
            with_it = done + more
        if (written := _decimal(format(with_it, "f"))) is not None:
            out[name] = {"__extn": {"fn": "decimal", "arg": written}}
    return out


def request(
    engine: GuardrailEngine,
    tool: str,
    args: dict[str, Any],
    ctx: ExecutionContext,
    state: SessionState | None = None,
) -> dict[str, Any]:
    """The Cedar request for a tool call, before the call is made. It names only what the tool's rules
    look at, and does not change `state`."""
    t = engine.policy.tools.get(tool, ToolPolicy())
    rules = t.conditions()
    names = {c.arg for c in rules if c.arg is not None} | set(t.approval.bind if t.approval else [])
    paths = {c.fact for c in rules if c.fact is not None}
    known = tool in engine.policy.tools
    paths |= {f for _, f, _ in _whose(tool, engine.policy)} if known else set()
    facts = {}
    for path in sorted(paths):
        ok, v = resolve(ctx.facts, path, args)
        if ok and v is not None:
            facts[path] = _fact(v)
    context: dict[str, Any] = {
        "authenticated": bool(ctx.authenticated),
        "tenant": str(ctx.tenant),
        "principal": {k: str(v) for k, v in ctx.principal.items() if v is not None},
        "arguments_valid": engine.arguments_valid(tool, args),
        "args": {k: _arg(args[k]) for k in sorted(names) if k in args},
        "facts": facts,
        "approval": "none",
        "totals": _totals(engine, tool, args, ctx, state),
    }
    if engine.policy.objects:
        named = known and all(b.records(args) for b in engine.policy.bound(tool))
        context["objects_said"] = named and engine.policy.not_said(tool, names_in(args)) is None
    if ctx.scopes is not None:
        context["scopes"] = sorted(ctx.scopes)
    risky = False
    if state is not None:
        key = "none"
        if t.idempotency is not None:
            k = args.get(t.idempotency.key_arg)
            if k and k == k:
                seen = state.idempotency.get(f"{tool}:{k}")
                key = "new" if seen is None else "retry" if seen == args_digest(args) else "reused"
        calls = state.calls.get(tool, [])
        if t.rate_limit is not None and t.rate_limit.per == "minute":
            now = time.time()
            calls = [c for c in calls if now - c < 60]
        context["session"] = {"saw": sorted(state.taint), "calls": len(calls), "key": key}
        risky = tool in engine.policy.tools and engine.risky(tool, state)
    bound = t.approval is not None and not t.approval.missing(args)
    if ctx.approval is not None and (risky or bound):
        asked = engine.approval_request(tool, args, ctx, risky=risky)
        context["approval"] = approval_status(ctx.approval, asked["binding_digest"])[0]
    return {
        "principal": {"type": "User", "id": str(ctx.principal.get("customer_id", "anonymous"))},
        "action": {"type": "Action", "id": tool},
        "resource": {"type": "Gateway", "id": engine.policy.id},
        "context": context,
    }
