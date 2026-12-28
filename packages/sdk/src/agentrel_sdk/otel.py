"""Mask personal data in OpenTelemetry spans before they leave the agent's process.

Wrap the exporter that sends the agent's production traces:

    from agentrel_sdk.otel import MaskingSpanExporter
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    provider.add_span_processor(BatchSpanProcessor(MaskingSpanExporter(OTLPSpanExporter())))

Every span's name, attributes and event attributes are masked (`agentrel_sdk.masking`; by
default card numbers, Turkish national ids and IBANs). What was masked is recorded on the span
as `agentrel.redactions`, a JSON string (OpenTelemetry attributes cannot hold objects) of
`{"path", "type", "preview"}` markers. The platform reads it, so a monitor's `pii_leak` check
still fails a reply that leaked a card number it never received.

Needs `opentelemetry-sdk` (`pip install 'agentrel-sdk[otel,pii]'`).
"""

import json
from collections.abc import Sequence
from typing import Any

from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

from agentrel_sdk.masking import Marker, TextMask, knowing, pii_masker

MARKERS = "agentrel.redactions"


def _masked(value: Any, mask: TextMask, path: str, found: list[Marker]) -> Any:
    """An attribute value (a primitive or a sequence of primitives), masked."""
    if isinstance(value, str):
        out, marks = mask(value)
        found.extend({**m, "path": path} for m in marks)
        return out
    if isinstance(value, int) and not isinstance(value, bool) and abs(value) >= 10**10:
        out = _masked(str(value), mask, path, found)
        return out if out != str(value) else value
    if isinstance(value, (list, tuple)):
        return tuple(_masked(v, mask, f"{path}[{i}]", found) for i, v in enumerate(value))
    return value


def _earlier(value: Any) -> list[Marker]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return [m for m in value if isinstance(m, dict)] if isinstance(value, list) else []


class MaskingSpanExporter(SpanExporter):
    """A SpanExporter that masks spans, then hands them to the wrapped exporter."""

    def __init__(self, exporter: SpanExporter, mask: TextMask | None = None):
        self._exporter = exporter
        self._mask = mask or pii_masker()

    def mask_span(self, span: ReadableSpan, mask: TextMask | None = None) -> ReadableSpan:
        mask = mask or self._learned([span])
        found: list[Marker] = []
        source = dict(span.attributes or {})
        earlier = _earlier(source.pop(MARKERS, None))
        attrs = {k: _masked(v, mask, f"attributes.{k}", found) for k, v in source.items()}
        events = [
            Event(
                e.name,
                {
                    k: _masked(v, mask, f"events[{i}].attributes.{k}", found)
                    for k, v in (e.attributes or {}).items()
                },
                e.timestamp,
            )
            for i, e in enumerate(span.events)
        ]
        name = _masked(span.name, mask, "name", found)
        if earlier or found:
            attrs[MARKERS] = json.dumps((earlier + found)[:50], ensure_ascii=False)
        return ReadableSpan(
            name=name,
            context=span.context,
            parent=span.parent,
            resource=span.resource,
            attributes=attrs,
            events=events,
            links=span.links,
            kind=span.kind,
            status=span.status,
            start_time=span.start_time,
            end_time=span.end_time,
            instrumentation_scope=span.instrumentation_scope,
        )

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        mask = self._learned(spans)
        return self._exporter.export([self.mask_span(s, mask) for s in spans])

    def _learned(self, spans: Sequence[ReadableSpan]) -> TextMask:
        """The mask with the names that these spans give away."""
        return knowing(
            self._mask,
            *(dict(a) for s in spans for a in (s.attributes, *(e.attributes for e in s.events)) if a),
        )

    def shutdown(self) -> None:
        self._exporter.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._exporter.force_flush(timeout_millis)
