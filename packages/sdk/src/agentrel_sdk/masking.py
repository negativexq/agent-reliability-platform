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
with their check digits, IBANs with mod-97; email and phone by pattern on request). It needs the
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
    unknown = set(types) - set(pii.PII_TYPES)
    if unknown:
        raise ValueError(f"unknown PII types: {sorted(unknown)}; known: {list(pii.PII_TYPES)}")
    chosen = list(types)

    def mask(text: str) -> tuple[str, list[Marker]]:
        masked, matches = pii.mask(text, chosen)
        return masked, [{"type": m.type, "preview": m.preview} for m in matches]

    return mask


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
    attrs = dict(span.get("attributes") or {})
    earlier = list(attrs.pop("agentrel.redactions", None) or [])
    attrs = mask_value(attrs, mask, "attributes", found)
    events = mask_value(span.get("events") or [], mask, "events", found)
    name = mask_value(span.get("name", ""), mask, "name", found)
    if earlier or found:
        attrs["agentrel.redactions"] = (earlier + found)[:50]
    return {**span, "name": name, "attributes": attrs, "events": events}
