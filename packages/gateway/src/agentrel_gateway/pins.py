"""The tool definitions a person has read (ADR-0039).

A model does what a tool's description says, and an MCP server can change it at any time. With
`tool_definitions` in the config, the gateway offers the definitions of that file, not those of the server,
and refuses a tool that its server now describes otherwise. `agentrel-gateway pin` writes the file, and its
diff is what a person reads.

The file is JSON, `{"servers": {server: {tool: definition}}}`, with the tool under the name the agent uses.
Characters that do not show, which can hide an instruction from the reader, are written as `\\u200b`.
"""

import json
from pathlib import Path
from typing import Any

import mcp_types as types

from agentrel_gateway.config import ConfigError, GatewayConfig

Definition = dict[str, Any]
Pins = dict[str, dict[str, Definition]]
GONE = "gone"


def definition(tool: types.Tool) -> Definition:
    """All a server says about a tool. Without `_meta`, which is not offered to the agent either."""
    body = tool.model_dump(mode="json", by_alias=True, exclude_none=True)
    body.pop("_meta", None)
    return body


def _same(a: Any, b: Any) -> bool:
    """The same JSON. Python alone would call `true` and `1` equal."""
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def differs(pinned: Definition, now: Definition) -> list[str]:
    """The parts in which they differ, by the names MCP gives them."""
    return [k for k in sorted({*pinned, *now}) if not _same(pinned.get(k), now.get(k))]


def dump(pins: Pins) -> str:
    text = json.dumps({"servers": pins}, indent=2, sort_keys=True, ensure_ascii=False)
    return "".join(c if c == "\n" or c.isprintable() else json.dumps(c)[1:-1] for c in text) + "\n"


def hidden(value: Any) -> bool:
    """Whether a text in it has characters that do not show (line breaks and tabs aside)."""
    if isinstance(value, str):
        return any(not c.isprintable() and c not in "\n\r\t" for c in value)
    if isinstance(value, dict):
        return any(hidden(x) for pair in value.items() for x in pair)
    return isinstance(value, list) and any(hidden(x) for x in value)


def load(path: Path) -> Pins:
    try:
        servers = json.loads(path.read_text(encoding="utf-8"))["servers"]
        for tools in servers.values():
            for d in tools.values():
                types.Tool.model_validate(d)
    except FileNotFoundError as exc:
        raise ConfigError(f"{path} does not exist: write it with `agentrel-gateway pin`") from exc
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ConfigError(f"{path} does not hold tool definitions: {str(exc)[:300]}") from exc
    return servers  # type: ignore[no-any-return]


def for_config(config: GatewayConfig) -> Pins | None:
    """The pinned definitions, with one for every MCP tool of the config, or None: nothing is pinned."""
    if config.tool_definitions is None:
        return None
    pins = load(config.path(config.tool_definitions))
    for name, server in config.mcp_servers.items():
        for tool in server.tools:
            got = pins.get(name, {}).get(tool)
            if got is None:
                raise ConfigError(f"tool {tool!r} of {name!r} is not pinned: run `agentrel-gateway pin`")
            if got["name"] != server.upstream_name(tool):
                raise ConfigError(f"tool {tool!r} of {name!r} is pinned as another tool, {got['name']!r}")
    return pins
