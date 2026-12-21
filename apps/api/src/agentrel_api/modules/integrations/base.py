"""Framework-independent agent integration contracts (§10)."""

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class Capabilities:
    """What the platform can actually observe through an adapter.

    Evaluators consult this: e.g. without `trajectory` a tool assertion is INCONCLUSIVE,
    never PASS.
    """

    output: bool = True
    trajectory: bool = False  # tool/LLM spans are available
    state: bool = False  # independent state snapshots are available
    reset: bool = False  # fixtures can be loaded into an isolated sandbox
    health: bool = False
    trace_source: str = "none"  # response | ingest | none
    faults: bool = False  # sandbox service faults can be installed (Chaos Lab)

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


@dataclass
class AgentRequest:
    message: str
    session_id: str
    turn_index: int
    history: list[dict[str, str]] = field(default_factory=list)
    input: dict[str, Any] = field(default_factory=dict)
    sandbox_id: str | None = None  # whose data it works on; the session's own when None


@dataclass
class ExecutionContext:
    trace_id: str
    parent_span_id: str
    timeout_s: float
    agent_config: dict[str, Any] = field(default_factory=dict)


@dataclass
class AgentResponse:
    output: str
    status_code: int
    latency_ms: float
    raw: Any = None
    structured: Any = None
    spans: list[dict[str, Any]] = field(default_factory=list)
    redactions: list[dict[str, Any]] = field(default_factory=list)  # what the agent masked


class AdapterError(Exception):
    """Infrastructure/integration failure. Never interpreted as a passing test."""


@runtime_checkable
class AgentAdapter(Protocol):
    capabilities: Capabilities

    async def invoke(self, request: AgentRequest, context: ExecutionContext) -> AgentResponse: ...

    async def health(self) -> bool: ...


@runtime_checkable
class StatefulAgentAdapter(Protocol):
    async def reset(self, session_id: str, fixture: dict[str, Any]) -> None: ...

    async def snapshot_state(self, session_id: str) -> dict[str, Any]: ...
