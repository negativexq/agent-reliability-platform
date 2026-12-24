"""Deployment targets: operator configuration loaded from a YAML file (settings.deploy_targets_file).

Users of the API only choose a target *by name* when an administrator creates an
environment. Everything that reaches the Docker CLI (container name, ports, labels,
environment variables, resource limits) comes from this file and is validated with strict
patterns, so nothing a web user sends can become a command-line argument (§28, §38).
"""

import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    ValidationError,
    model_validator,
)

from agentrel_api.core.canonical import sha256_digest
from agentrel_api.core.config import get_settings
from agentrel_api.core.errors import brief_errors

NAME = r"^[a-z0-9][a-z0-9_.-]{1,62}$"
LABEL_KEY = r"^[a-z0-9][a-z0-9_.-]{0,99}$"
LABEL_VALUE = r"^[A-Za-z0-9][A-Za-z0-9_.:+-]{0,127}$"
ENV_KEY = r"^[A-Z][A-Z0-9_]{0,63}$"
SECRET_REF = r"^secret:[A-Z][A-Z0-9_]{0,63}$"
IMAGE_ID = r"^sha256:[0-9a-f]{64}$"

EnvValue = Annotated[str, StringConstraints(max_length=500, pattern=r"^[^\n\r\x00]*$")]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Resources(_Strict):
    memory: str = Field(default="512m", pattern=r"^[1-9][0-9]{0,4}[mg]$")
    cpus: str = Field(default="1.0", pattern=r"^(0\.[1-9]|[1-8](\.[0-9])?)$")
    pids: int = Field(default=256, ge=32, le=4096)


HEADER = r"^[A-Za-z0-9-]{1,64}$"


class SmokeCheck(_Strict):
    """One real request after the health endpoint answers. An agent can be up and still unable
    to do its work (no model provider, a fallback reply): `/ready` answers either way. The
    deployment is healthy only if this request returns `expect_status` and its JSON reply matches
    `expect`, in the filter language of the state checks (`model__isnull: false`).

    Header values may be secret references (`secret:NAME`, from AGENTREL_SECRET_NAME); the string
    `{deployment_id}` anywhere in the body becomes the deployment's id."""

    method: Literal["GET", "POST"] = "POST"
    path: str = Field(pattern=r"^/[A-Za-z0-9/_.-]{0,100}$")
    headers: dict[Annotated[str, StringConstraints(pattern=HEADER)], EnvValue] = Field(default_factory=dict)
    body: dict[str, Any] | None = None
    expect_status: int = Field(default=200, ge=100, le=599)
    expect: dict[str, Any] = Field(default_factory=dict)
    timeout_seconds: int = Field(default=60, ge=1, le=300)
    # a provider hiccup reads like a missing provider (ACSP replies from fallbacks either way):
    # one failed request does not decide, `attempts` in a row do
    attempts: int = Field(default=2, ge=1, le=5)
    retry_delay_seconds: float = Field(default=3.0, ge=0, le=60)

    @model_validator(mode="after")
    def _known_operators(self) -> "SmokeCheck":
        from agentrel_api.modules.evaluations.evaluators.state import match_filter

        match_filter({}, self.expect)  # raises on an unknown operator
        for k, v in self.headers.items():
            if v.startswith("secret:") and not re.match(SECRET_REF, v):
                raise ValueError(f"invalid secret reference for header {k}")
        return self


def _check_behavior(env: dict[str, str], behavior: list[str]) -> None:
    if len(set(behavior)) != len(behavior):
        raise ValueError("behavior lists a key twice")
    for k in behavior:
        if k not in env:
            raise ValueError(f"behavior key {k} is not set in env")
        if env[k].startswith("secret:"):
            # a credential is not behavior, and its value is never stored to compare
            raise ValueError(f"behavior key {k} is a secret reference; list only literal settings")


class Isolation(_Strict):
    """The agent's container reaches the tool gateway and nothing else (ADR-0045). It joins only `network`,
    an internal Docker network the gateway is on too, which has no way out. Nothing gets in that way either,
    so a small container beside it forwards the published port. With `gateway` and `probe_token` each
    deployment is also tried from the agent's own place: what it can connect to is signed by the gateway,
    and a deployment that can go around it is unhealthy."""

    network: str = Field(pattern=NAME)
    helper_image: str = Field(
        default="agentrel-py:dev",
        pattern=r"^[a-z0-9][a-zA-Z0-9./:@_-]{0,199}$",
        description="an image with `agentrel-gateway`, already on the engine",
    )
    gateway: str | None = Field(
        default=None,
        pattern=r"^https?://[A-Za-z0-9._:-]{1,200}$",
        description="the gateway's address as the agent sees it",
    )
    probe_token: str | None = Field(default=None, pattern=SECRET_REF)

    @model_validator(mode="after")
    def _both_or_none(self) -> "Isolation":
        if (self.gateway is None) != (self.probe_token is None):
            raise ValueError("isolation.gateway and isolation.probe_token go together")
        return self


class DockerLocalTarget(_Strict):
    """A container on the Docker engine the worker can reach, published on 127.0.0.1 only."""

    adapter: Literal["docker_local"]
    description: str = ""
    container_name: str = Field(pattern=NAME)
    host_port: int = Field(ge=1024, le=65535)
    container_port: int = Field(default=8100, ge=1, le=65535)
    require_labels: dict[
        Annotated[str, StringConstraints(pattern=LABEL_KEY)],
        Annotated[str, StringConstraints(pattern=LABEL_VALUE)],
    ] = Field(default_factory=dict)
    env: dict[Annotated[str, StringConstraints(pattern=ENV_KEY)], EnvValue] = Field(default_factory=dict)
    # the env keys that shape what the agent does (model, its parameters): with the image they
    # are the agent a release evaluated (ADR-0024). Ports, URLs, telemetry and keys are not.
    behavior: list[Annotated[str, StringConstraints(pattern=ENV_KEY)]] = Field(
        default_factory=list, max_length=32
    )
    extra_hosts: list[
        Annotated[str, StringConstraints(pattern=r"^[a-z0-9.-]{1,100}:(host-gateway|[0-9.]{7,15})$")]
    ] = Field(default_factory=list, max_length=4)
    health_path: str = Field(default="/health", pattern=r"^/[A-Za-z0-9/_.-]{0,100}$")
    health_timeout_seconds: int = Field(default=30, ge=1, le=300)
    resources: Resources = Field(default_factory=Resources)
    smoke: SmokeCheck | None = None
    isolation: Isolation | None = None

    @model_validator(mode="after")
    def _version_label(self) -> "DockerLocalTarget":
        if "org.agentrel.version" in self.require_labels:
            raise ValueError("org.agentrel.version is checked against the agent version automatically")
        _check_behavior(self.env, self.behavior)
        return self

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self.host_port}"


class ManifestTarget(_Strict):
    """An environment the platform cannot reach (on-premise customer). Deploying writes a
    digest-pinned manifest that the customer's operator applies; health is not observable."""

    adapter: Literal["manifest"]
    description: str = ""
    require_labels: dict[
        Annotated[str, StringConstraints(pattern=LABEL_KEY)],
        Annotated[str, StringConstraints(pattern=LABEL_VALUE)],
    ] = Field(default_factory=dict)
    registry: str = Field(default="", max_length=200, pattern=r"^[a-z0-9./:-]*$")

    @model_validator(mode="after")
    def _behavior(self) -> "ManifestTarget":
        _check_behavior(self.env, self.behavior)
        return self

    env: dict[Annotated[str, StringConstraints(pattern=ENV_KEY)], EnvValue] = Field(default_factory=dict)
    # the env keys that shape what the agent does (model, its parameters): with the image they
    # are the agent a release evaluated (ADR-0024). Ports, URLs, telemetry and keys are not.
    behavior: list[Annotated[str, StringConstraints(pattern=ENV_KEY)]] = Field(
        default_factory=list, max_length=32
    )


Target = Annotated[DockerLocalTarget | ManifestTarget, Field(discriminator="adapter")]


class TargetsFile(_Strict):
    targets: dict[Annotated[str, StringConstraints(pattern=NAME)], Target] = Field(default_factory=dict)


class TargetConfigError(ValueError):
    pass


def parse_targets(raw: str) -> dict[str, DockerLocalTarget | ManifestTarget]:
    try:
        data = yaml.safe_load(raw) or {}
        return dict(TargetsFile.model_validate(data).targets)
    except yaml.YAMLError as exc:
        raise TargetConfigError(f"invalid YAML: {exc}") from exc
    except ValidationError as exc:
        raise TargetConfigError(f"invalid deployment targets: {brief_errors(exc)}") from exc


@lru_cache
def _load(path: str, mtime: float) -> dict[str, DockerLocalTarget | ManifestTarget]:
    return parse_targets(Path(path).read_text())


def load_targets() -> dict[str, DockerLocalTarget | ManifestTarget]:
    path = get_settings().deploy_targets_file
    p = Path(path)
    if not p.is_file():
        return {}
    return _load(str(p.resolve()), p.stat().st_mtime)


def get_target(name: str) -> DockerLocalTarget | ManifestTarget:
    t = load_targets().get(name)
    if t is None:
        raise TargetConfigError(f"deployment target '{name}' is not configured")
    return t


def env_values(target: DockerLocalTarget | ManifestTarget) -> tuple[dict[str, str], list[str]]:
    """Literal values and the names of variables whose value is a secret reference. Secret
    values are resolved from AGENTREL_SECRET_<NAME> in the worker's environment at deploy time
    and never stored."""
    literal, secrets = {}, []
    for k, v in target.env.items():
        if v.startswith("secret:"):
            if not re.match(SECRET_REF, v):
                raise TargetConfigError(f"invalid secret reference for {k}")
            secrets.append(k)
        else:
            literal[k] = v
    return literal, secrets


def resolve_ref(value: str, what: str) -> str:
    """A literal, or the value of a `secret:NAME` reference from AGENTREL_SECRET_NAME."""
    if not value.startswith("secret:"):
        return value
    name = value.removeprefix("secret:")
    secret = os.environ.get(f"AGENTREL_SECRET_{name}")  # same convention as adapter headers
    if not secret:
        raise TargetConfigError(
            f"secret {name} (for {what}) is not configured: set AGENTREL_SECRET_{name} for the worker"
        )
    return secret


def resolve_secrets(target: DockerLocalTarget | ManifestTarget) -> dict[str, str]:
    return {k: resolve_ref(v, k) for k, v in target.env.items() if v.startswith("secret:")}


def target_from_snapshot(snapshot: dict[str, Any]) -> DockerLocalTarget | ManifestTarget:
    """The target configuration a deployment recorded (`Deployment.target_config`)."""
    try:
        return TypeAdapter(Target).validate_python(snapshot)
    except ValidationError as exc:
        raise TargetConfigError(f"recorded target configuration is invalid: {brief_errors(exc)}") from exc


def config_ref(name: str, target: DockerLocalTarget | ManifestTarget) -> str:
    """Reference to the exact target configuration a deployment used. Secret *names* are
    part of it, secret values are not."""
    return f"{name}@{sha256_digest(snapshot(target))}"


def snapshot(target: DockerLocalTarget | ManifestTarget) -> dict[str, Any]:
    """The configuration as recorded and hashed; an empty `behavior` or `isolation` is left out, so a
    target that declares none keeps the reference it had before the field existed."""
    out = target.model_dump(mode="json")
    for later in ("behavior", "isolation"):
        if not out.get(later):
            out.pop(later, None)
    return out


def behavior_of(target: DockerLocalTarget | ManifestTarget) -> dict[str, str]:
    """The behavioral settings the target declares, with their values (never secrets)."""
    return {k: target.env[k] for k in sorted(target.behavior)}


def behavior_digest(artifact_digest: str, target: DockerLocalTarget | ManifestTarget) -> str | None:
    """The behavioral fingerprint (ADR-0024): the image and the settings that shape what it does.
    None when the target declares no behavior: then only the artifact can be compared."""
    if not target.behavior:
        return None
    return sha256_digest({"artifact": artifact_digest, "behavior": behavior_of(target)})


def describe(name: str, target: DockerLocalTarget | ManifestTarget) -> dict[str, Any]:
    literal, secrets = env_values(target)
    out: dict[str, Any] = {
        "name": name,
        "adapter": target.adapter,
        "description": target.description,
        "config_ref": config_ref(name, target),
        "require_labels": dict(target.require_labels),
        "env": sorted(literal),
        "secret_env": sorted(secrets),
        "behavior": behavior_of(target),
        "health_observable": target.adapter == "docker_local",
    }
    if isinstance(target, DockerLocalTarget):
        out["endpoint"] = target.endpoint
        out["container_name"] = target.container_name
        out["isolated"] = target.isolation is not None
    return out
