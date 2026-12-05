"""Adds a random CS_GATEWAY_TOKEN_KEY to .env if it is missing or empty (demo only), and
CS_GATEWAY_AGENT_KEY, the demo agent's credential at the standalone tool gateway (ADR-0021),
and CS_HELPDESK_CLIENT_SECRET, the gateway's own client secret at the demo's helpdesk MCP server.

The deployment worker resolves `secret:CS_GATEWAY_TOKEN_KEY` (infra/deploy-targets.yaml) from
AGENTREL_SECRET_CS_GATEWAY_TOKEN_KEY, the platform's convention for secret references, so the
same value is written there too.
"""

from __future__ import annotations  # `make setup` runs it with the system python3

import re
import secrets
from pathlib import Path

env = Path(".env")
text = env.read_text() if env.exists() else ""


def _value(name: str) -> str | None:
    m = re.search(rf"^{name}=(.+)$", text, re.M)
    return m.group(1).strip() if m else None


def _set(name: str, value: str) -> None:
    global text
    text = re.sub(rf"^{name}=\s*$\n?", "", text, flags=re.M)
    text += ("" if text.endswith("\n") or not text else "\n") + f"{name}={value}\n"


key = _value("CS_GATEWAY_TOKEN_KEY")
changed = False
if not key:
    key = secrets.token_hex(24)
    _set("CS_GATEWAY_TOKEN_KEY", key)
    changed = True
if not _value("AGENTREL_SECRET_CS_GATEWAY_TOKEN_KEY"):
    _set("AGENTREL_SECRET_CS_GATEWAY_TOKEN_KEY", key)
    changed = True
if not _value("CS_GATEWAY_AGENT_KEY"):
    _set("CS_GATEWAY_AGENT_KEY", secrets.token_hex(24))
    changed = True
if not _value("CS_HELPDESK_CLIENT_SECRET"):
    _set("CS_HELPDESK_CLIENT_SECRET", secrets.token_hex(24))
    changed = True
if changed:
    env.write_text(text)
