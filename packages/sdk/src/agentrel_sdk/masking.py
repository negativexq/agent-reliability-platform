"""Mask personal data before anything leaves the agent's process.

    from agentrel_sdk import create_app
    from agentrel_sdk.masking import pii_masker

    app = create_app(MyAgent(), mask=pii_masker())

A mask is a function from text to (masked text, markers). It is applied to the reply, the
structured output, every span (name, attributes, events) and the state snapshot, recursively,
and to integers that hold an identifier (a national id kept as a number). Each marker says what
was masked: `{"type": "credit_card", "preview": "************1111"}`. The SDK adds where it was
found (`path`) and sends the markers along, so the platform still sees that the agent leaked a
card number although it never receives the number:

- span markers go into the span's `agentrel.redactions` attribute, as the platform's own
  ingestion masking does;
- reply and structured-output markers go into the response's `redactions` list.

`pii_masker` uses the platform's own detectors (card numbers with Luhn, Turkish national ids
with their check digits, IBANs with mod-97; on request email and phone by pattern, and names and
addresses). Names are learned from the fields and words that say so and found again in the whole
answer: a mask may have a method `knowing(*values)` that returns the mask to use for them. It needs the
`agentrel-guardrails` package (`pip install agentrel-sdk[pii]`).
"""

from collections.abc import Callable, Sequence
from typing import Any

Marker = dict[str, Any]
TextMask = Callable[[str], tuple[str, list[Marker]]]

DEFAULT_TYPES = ("credit_card", "tr_national_id", "iban")


def pii_masker(types: Sequence[str] = DEFAULT_TYPES) -> TextMask:
    """A mask for the given PII types, with the platform's detectors."""
    try:
        from agentrel_guardrails import pii
    except ImportError as exc:  # pragma: no cover - depends on the installation
        raise ImportError("pii_masker needs agentrel-guardrails: pip install 'agentrel-sdk[pii]'") from exc
    unknown = set(types) - set(pii.ALL_TYPES)
    if unknown:
        raise ValueError(f"unknown PII types: {sorted(unknown)}; known: {list(pii.ALL_TYPES)}")
    return _PiiMask(tuple(types))


class _PiiMask:
    def __init__(self, types: tuple[str, ...], known: Any = None):
        self._types, self._known = types, known

    def __call__(self, text: str) -> tuple[str, list[Marker]]:
        from agentrel_guardrails import pii

        masked, matches = pii.mask(text, self._types, known=self._known)
        return masked, [{"type": m.type, "preview": m.preview} for m in matches]

    def knowing(self, *values: Any) -> TextMask:
        from agentrel_guardrails import people

        if set(people.PEOPLE_TYPES).isdisjoint(self._types):
            return self
        return _PiiMask(self._types, people.learn(values, self._known))


def knowing(mask: TextMask, *values: Any) -> TextMask:
    """The mask to use for values that belong together, so a name in one is found in the others."""
    learned = getattr(mask, "knowing", None)
    return learned(*values) if callable(learned) else mask


def mask_value(value: Any, mask: TextMask, path: str, found: list[Marker]) -> Any:
    """Applies a text mask to every string (and identifier-sized integer) inside `value`;
    appends a marker with its `path` to `found` for each masked value."""
    if isinstance(value, dict):
        return {k: mask_value(v, mask, f"{path}.{k}" if path else str(k), found) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask_value(v, mask, f"{path}[{i}]", found) for i, v in enumerate(value)]
    if isinstance(value, int) and not isinstance(value, bool) and abs(value) >= 10**10:
        masked = mask_value(str(value), mask, path, found)
        return masked if masked != str(value) else value
    if isinstance(value, str) and value:
        masked, marks = mask(value)
        if marks or masked != value:
            found.extend({**m, "path": path} for m in marks)
            return masked
    return value


def mask_span(span: dict[str, Any], mask: TextMask) -> dict[str, Any]:
    """A copy of an exported span with its name, attributes and events masked; the markers are
    added to (never replace) the span's `agentrel.redactions` attribute."""
    found: list[Marker] = []
    mask = knowing(mask, span)
    attrs = dict(span.get("attributes") or {})
    earlier = list(attrs.pop("agentrel.redactions", None) or [])
    attrs = mask_value(attrs, mask, "attributes", found)
    events = mask_value(span.get("events") or [], mask, "events", found)
    name = mask_value(span.get("name", ""), mask, "name", found)
    if earlier or found:
        attrs["agentrel.redactions"] = (earlier + found)[:50]
    return {**span, "name": name, "attributes": attrs, "events": events}
