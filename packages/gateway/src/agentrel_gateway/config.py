"""Gateway configuration (YAML), written by the operator.

Secrets are never in the file: `env:NAME` reads an environment variable when the gateway starts.
"""

import os
import re
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

_ENV = re.compile(r"^env:([A-Z_][A-Z0-9_]*)$")
Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,64}$")]


class ConfigError(ValueError):
    pass


def resolve(value: str) -> str:
    """`env:NAME` → the variable's value; anything else as written."""
    m = _ENV.match(value)
    if not m:
        return value
    got = os.environ.get(m.group(1))
    if not got:
        raise ConfigError(f"environment variable {m.group(1)} is not set")
    return got


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AgentCredential(_Strict):
    """A caller the gateway accepts. The receipt's `act` comes from here, never from the request."""

    credential_id: Name
    token: str = Field(description="env:NAME holding the bearer token the agent sends")
    version_id: str | None = None
    artifact_digest: str | None = None


class Upstream(_Strict):
    url: str
    # sent on every call; values may be env:NAME. The agent's own headers are never passed on.
    headers: dict[str, str] = {}
    # request headers copied from the agent's call (e.g. a sandbox id); Authorization and Cookie never
    forward_headers: list[str] = []
    timeout_s: float = Field(default=10, gt=0, le=120)
    # the upstream signs its responses: Ed25519 public keys by key id (base64)
    attestation_keys: dict[str, str] = {}

    @model_validator(mode="after")
    def _no_credentials_forwarded(self) -> "Upstream":
        banned = {"authorization", "cookie", "proxy-authorization"}
        if any(h.lower() in banned for h in self.forward_headers):
            raise ValueError("the agent's credentials are never forwarded upstream (no token passthrough)")
        return self


class ApprovalLookup(_Strict):
    """The gateway reads the approval itself from the system of record; the agent only names it."""

    tool: str  # a configured route that returns the approval record
    id_arg: str = "approval_id"


class Route(_Strict):
    upstream: str
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"
    path: str  # /orders/{order_id}: placeholders are filled from the arguments
    query: dict[str, str] = {}  # query parameter -> argument
    body: Literal["arguments", "none"] = "none"
    # arguments sent upstream but left out of the receipt's digest and preview (e.g. a one-time code)
    secret_args: list[str] = []
    # the upstream refuses calls without this gateway's capability token (the operator's declaration)
    enforced: bool = False
    approval: ApprovalLookup | None = None


class Platform(_Strict):
    url: str
    api_key: str = Field(description="env:NAME holding the gateway key from the platform")
    batch: int = Field(default=200, ge=1, le=500)
    interval_s: float = Field(default=2, gt=0)


class Signing(_Strict):
    key_id: str
    key_file: str  # base64 of the 32-byte Ed25519 seed, owner-only permissions
    custody: Literal["file", "kms", "tee"] = "file"


class GatewayConfig(_Strict):
    gateway_id: Name
    agent: str = Field(description="agent slug or id in the platform: the receipt's act.agent_id")
    mode: Literal["enforce", "log_only"] = "enforce"
    policy: str = Field(description="guardrail policy file (ADR-0015), relative to this file")
    signing: Signing
    spool_dir: str
    checkpoint_s: float = Field(default=60, gt=0)
    token_key: str | None = Field(default=None, description="env:NAME of the capability token key")
    token_header: str = "X-Gateway-Token"
    platform: Platform | None = None
    agents: list[AgentCredential] = Field(min_length=1)
    upstreams: dict[str, Upstream]
    tools: dict[str, Route]
    # Python hook `module:function(tool, args, result, session)` that records facts and the
    # caller's identity from upstream answers (ADR-0015: facts come from the system of record)
    observer: str | None = None
    base_dir: Path = Field(default=Path("."), exclude=True)

    @model_validator(mode="after")
    def _routes_resolve(self) -> "GatewayConfig":
        for name, r in self.tools.items():
            if r.upstream not in self.upstreams:
                raise ValueError(f"tool {name!r}: unknown upstream {r.upstream!r}")
            if r.approval and r.approval.tool not in self.tools:
                raise ValueError(f"tool {name!r}: approval lookup {r.approval.tool!r} is not a route")
        if len({a.credential_id for a in self.agents}) != len(self.agents):
            raise ValueError("credential ids must be different")
        return self

    def path(self, value: str) -> Path:
        p = Path(value)
        return p if p.is_absolute() else self.base_dir / p


def load_config(path: str | Path, overrides: dict[str, Any] | None = None) -> GatewayConfig:
    path = Path(path)
    try:
        raw = yaml.safe_load(path.read_text()) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    raw.update(overrides or {})
    try:
        return GatewayConfig.model_validate({**raw, "base_dir": path.parent.resolve()})
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
