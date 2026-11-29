"""Adapter registry. Tests may replace an entry (e.g. with an in-memory fake)."""

from collections.abc import Callable
from typing import Any

from agentrel_api.modules.deployments.adapters.base import DeploymentAdapter
from agentrel_api.modules.deployments.adapters.docker_local import DockerLocalAdapter
from agentrel_api.modules.deployments.adapters.manifest import ManifestAdapter

FACTORIES: dict[str, Callable[[], Any]] = {
    "docker_local": DockerLocalAdapter,
    "manifest": ManifestAdapter,
}


def get_adapter(name: str) -> DeploymentAdapter:
    factory = FACTORIES.get(name)
    if factory is None:
        raise KeyError(f"no deployment adapter '{name}'")
    adapter: DeploymentAdapter = factory()
    return adapter
