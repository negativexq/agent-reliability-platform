"""Minimal, safe templating for adapter request mapping.

Only `{{dotted.path}}` lookups are supported — no expressions, filters or code. A string that
is exactly one placeholder keeps the referenced value's type (dict, int, ...).
"""

import re
from typing import Any

_PLACEHOLDER = re.compile(r"\{\{\s*([a-zA-Z0-9_.\-]+)\s*\}\}")
_MISSING = object()


def lookup(data: Any, path: str, default: Any = _MISSING) -> Any:
    cur = data
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            if default is _MISSING:
                raise KeyError(path)
            return default
    return cur


def render(template: Any, ctx: dict[str, Any]) -> Any:
    if isinstance(template, dict):
        return {k: render(v, ctx) for k, v in template.items()}
    if isinstance(template, list):
        return [render(v, ctx) for v in template]
    if isinstance(template, str):
        full = _PLACEHOLDER.fullmatch(template.strip())
        if full:
            return lookup(ctx, full.group(1), None)
        return _PLACEHOLDER.sub(lambda m: str(lookup(ctx, m.group(1), "")), template)
    return template
