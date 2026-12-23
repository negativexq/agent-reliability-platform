"""The server's skills: how several tools make one job (ADR-0044).

A tool's description says what the tool does. Which tools to call in which order, what to ask a
person and what not to do is a skill: a `SKILL.md` in `skills/<name>/`, served by the MCP Skills
extension (`io.modelcontextprotocol/skills`). Nobody has to copy a file: whoever connects the
server has them, at the version that fits its tools. Clients that do not know the extension read
the same texts with the `guide` tool.

These files are part of the program. Nothing a user, an agent or a workspace member wrote goes into
them, because a model follows them. That is why they come without the agent-data markers.
"""

import hashlib
from collections.abc import Sequence
from pathlib import Path
from typing import Any, NamedTuple

import yaml
from mcp.server.context import ServerRequestContext
from mcp.server.extension import Extension, MethodBinding, ResourceBinding
from mcp.server.mcpserver.resources import TextResource
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS, PaginatedRequestParams, RequestParams

HERE = Path(__file__).with_name("skills")
NAMES = ("investigate-finding", "fix-blocked-release", "write-scenario", "connect-agent")
FRESH_MS = 3_600_000  # they change only when the platform is updated


class Skill(NamedTuple):
    name: str
    description: str
    frontmatter: dict[str, Any]
    text: str  # the file as served
    body: str  # without the frontmatter

    @property
    def uri(self) -> str:
        return f"skill://agentreliability/{self.name}/SKILL.md"

    def entry(self) -> dict[str, Any]:
        raw = self.text.encode()
        file = {"uri": self.uri, "digest": f"sha256:{hashlib.sha256(raw).hexdigest()}", "size": len(raw)}
        return {"uri": self.uri, "frontmatter": self.frontmatter, "resources": [file]}


def _read(name: str) -> Skill:
    text = (HERE / name / "SKILL.md").read_text(encoding="utf-8")
    _, head, body = text.split("---\n", 2)
    front = yaml.safe_load(head)
    if front["name"] != name:
        raise ValueError(f"skill {name}: its frontmatter names {front['name']}")
    return Skill(name, front["description"], front, text, body.strip())


ALL = tuple(_read(n) for n in NAMES)


def get(name: str) -> Skill:
    return next(s for s in ALL if s.name == name)


class GetSkillParams(RequestParams):
    uri: str


async def _list(ctx: ServerRequestContext[Any, Any], params: PaginatedRequestParams) -> dict[str, Any]:
    return {**_FRESH, "skills": [s.entry() for s in ALL]}


async def _get(ctx: ServerRequestContext[Any, Any], params: GetSkillParams) -> dict[str, Any]:
    for s in ALL:
        if s.uri == params.uri:
            return {**_FRESH, "skill": s.entry()}
    raise MCPError(INVALID_PARAMS, f"no skill {params.uri}: skills/list has them")


# the same for every workspace, so a shared cache may keep them
_FRESH = {"resultType": "complete", "ttlMs": FRESH_MS, "cacheScope": "public"}


class Skills(Extension):
    identifier = "io.modelcontextprotocol/skills"

    def resources(self) -> Sequence[ResourceBinding]:
        return [
            ResourceBinding(
                TextResource(
                    uri=s.uri,
                    name=s.name,
                    description=s.description,
                    mime_type="text/markdown",
                    text=s.text,
                )
            )
            for s in ALL
        ]

    def methods(self) -> Sequence[MethodBinding]:
        return [
            MethodBinding("skills/list", PaginatedRequestParams, _list),
            MethodBinding("skills/get", GetSkillParams, _get),
        ]
