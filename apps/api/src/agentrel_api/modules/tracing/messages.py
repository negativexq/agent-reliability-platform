"""What a span's text holds once the wrapping of its framework is off.

A tool's answer and an agent's last word are written down in many ways (checked against real output of
LangGraph, PydanticAI, CrewAI and the OpenAI Agents SDK, and MCP's own form): plain, as JSON in a text, as a
message with a role, as a list of text parts, or as the whole conversation."""

import json
from typing import Any

HIDDEN = (None, "", "[REDACTED]", "__REDACTED__")
_MESSAGES = ("human", "ai", "tool", "assistant", "user", "message", "AIMessage", "ToolMessage")
_MOST = 20  # wrappings inside each other; real ones have three or four


def _part(v: Any) -> str | None:
    if isinstance(v, dict) and v.get("type") in ("text", "output_text"):
        text = v.get("text", v.get("content"))
        return text if isinstance(text, str) else None
    return None


def unwrapped(value: Any) -> Any:
    """The answer itself: a dict or list when it is data, else its text; None when it was not recorded.
    Of a conversation it is the last message."""
    for _ in range(_MOST):
        if isinstance(value, str):
            if value in HIDDEN:
                return None
            try:
                read = json.loads(value) if value.lstrip()[:1] in ("{", "[", '"') else value
            except (ValueError, RecursionError):
                return value
            if read == value:
                return value
            value = read
        elif isinstance(value, dict):
            data, content = value.get("data"), value.get("content")
            if (text := _part(value)) is not None:
                value = text
            elif isinstance(value.get("messages"), list) and value["messages"]:
                value = value["messages"][-1]
            elif value.get("type") in _MESSAGES and isinstance(data, dict) and "content" in data:
                value = data["content"]
            elif "role" in value and isinstance(value.get("parts"), list):
                value = value["parts"]
            elif "content" in value and (
                "role" in value
                or value.get("type") in _MESSAGES
                or (isinstance(content, list) and content and all(_part(c) is not None for c in content))
            ):
                value = content
            else:
                return value
        elif isinstance(value, list) and value:
            texts = [t for v in value if (t := _part(v)) is not None]
            if texts:
                value = "\n".join(texts)
            elif isinstance(value[-1], dict) and ("role" in value[-1] or value[-1].get("type") in _MESSAGES):
                value = value[-1]
            else:
                return value
        else:
            return value
    return None


def text_of(value: Any) -> str | None:
    got = unwrapped(value)
    if got is None or got in ("", [], {}):
        return None
    return got if isinstance(got, str) else json.dumps(got, ensure_ascii=False)
