"""What an agent looked up: the searches in a trace, and what came back from them (ADR-0074).

A retriever or a search of the agent's memory writes what it found in one of these places:

- `gen_ai.retrieval.documents`, `gen_ai.memory.records` (OpenTelemetry): a list. A document has an id and a
  score, and may have more. The text is not part of the convention;
- `retrieval.documents.0.document.content` and so on (OpenInference), also for a reranker;
- `output.value`: the whole answer of the search, as JSON or text.

Which one an agent uses is not asked. What matters is whether the text is there: "found d1" does not say what
d1 says, and "found nothing" is not the same as "did not say".
"""

import json
import re
from typing import Any

from agentrel_api.modules.tracing import genai

RETRIEVED = ("output.value", "gen_ai.retrieval.documents", "retrieval.documents", "reranker.output_documents")
MEMORY_RECORDS = "gen_ai.memory.records"
QUERIES = ("gen_ai.retrieval.query.text", "gen_ai.memory.query.text", "input.value")
# what a sender writes in place of content it keeps out (this platform, OpenInference)
HIDDEN = (None, "", "[REDACTED]", "__REDACTED__")
_LISTS = tuple(k for k in (*RETRIEVED, MEMORY_RECORDS) if k != "output.value")
_ONE = re.compile(rf"^(?:{'|'.join(map(re.escape, _LISTS))})[.\[](\d+)\]?\.(.+)$")
_ABOUT = ("id", "score", "metadata")  # both conventions: which document it was, not what is in it


def is_search(span: dict[str, Any]) -> bool:
    """It asks a retriever or the agent's memory for something."""
    if span.get("kind") == "tool":  # judged by its arguments and result
        return False
    return span.get("kind") == "retrieval" or genai.memory_access(span) == "read"


def _value(v: Any) -> Any:
    if isinstance(v, str):
        try:
            return json.loads(v)
        except (ValueError, RecursionError):
            return v
    return v


def _document(entry: Any) -> dict[str, Any]:
    """`{id?, score?, metadata?, content?}`. Without `content` the trace says which document it was, and
    not what it says."""
    if not isinstance(entry, dict):
        return {} if entry in HIDDEN else {"content": entry}
    fields = {str(k).removeprefix("document."): v for k, v in entry.items()}
    if set(fields) == {"document"} and isinstance(fields["document"], dict):
        fields = fields["document"]
    out = {k: fields[k] for k in _ABOUT if fields.get(k) not in HIDDEN}
    said = {k: v for k, v in fields.items() if k not in _ABOUT and v not in HIDDEN}
    if said:
        out["content"] = next(iter(said.values())) if len(said) == 1 else said
    return out


def _listed(attrs: dict[str, Any]) -> list[dict[str, Any]] | None:
    """The documents the span lists one by one. None: it has no list."""
    out: list[dict[str, Any]] | None = None
    apart: dict[tuple[str, int], dict[str, Any]] = {}
    for key, raw in attrs.items():
        if m := _ONE.match(key):
            apart.setdefault((key[: m.start(1)], int(m[1])), {})[m[2]] = raw
        elif key in _LISTS and raw not in HIDDEN:
            value = _value(raw)
            out = [*(out or []), *map(_document, value if isinstance(value, list) else [value])]
    if apart:
        out = [*(out or []), *(_document(apart[k]) for k in sorted(apart))]
    return out


def found(attrs: dict[str, Any]) -> list[dict[str, Any]] | None:
    """What a search brought back. `[]`: nothing. None: the span does not say."""
    listed = _listed(attrs)
    if listed is not None and all("content" in d for d in listed):
        return listed
    whole = attrs.get("output.value")
    if whole in HIDDEN:
        return listed
    value = _value(whole)
    return [_document(value)] if value not in (*HIDDEN, [], {}) else []


def looked_up(spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The searches in the order they were made: `{step, name, query?, documents, failed?}`, with the
    documents as `found` gives them. A document that an earlier search brought back word for word is not
    repeated: a reranker returns what the retriever before it had found."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for s in sorted((s for s in spans if is_search(s)), key=lambda s: str(s.get("start_time") or "")):
        attrs = s.get("attributes") or {}
        search: dict[str, Any] = {
            "step": "memory" if genai.is_memory(s) else "retrieval",
            "name": str(s.get("name") or ""),
        }
        query = next((attrs[k] for k in QUERIES if attrs.get(k) not in HIDDEN), None)
        if query is not None:
            search["query"] = query
        documents = found(attrs)
        if documents is None and s.get("status") == "error":
            documents, search["failed"] = [], True
        if documents:
            new = []
            for d in documents:
                same = json.dumps(d.get("content"), sort_keys=True, default=str) if "content" in d else None
                if same is None or same not in seen:
                    new.append(d)
                if same is not None:
                    seen.add(same)
            if not new:
                continue
            documents = new
        out.append({**search, "documents": documents})
    return out
