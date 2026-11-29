"""Adapter protocols (§10). Implement `invoke`; implement `reset` + `snapshot_state` to let the
platform verify side effects against an isolated state. Capabilities are derived from what
the class actually implements — never declared optimistically."""

from typing import Any, Protocol, runtime_checkable

from agentrel_sdk.types import AgentRequest, AgentResponse, ExecutionContext


@runtime_checkable
class AgentAdapter(Protocol):
    def invoke(self, request: AgentRequest, context: ExecutionContext) -> AgentResponse | Any: ...


@runtime_checkable
class StatefulAgentAdapter(Protocol):
    def reset(self, session_id: str, fixture: dict[str, Any]) -> Any: ...

    def snapshot_state(self, session_id: str) -> dict[str, Any] | Any: ...


def capabilities_of(adapter: Any) -> dict[str, Any]:
    stateful = callable(getattr(adapter, "reset", None)) and callable(
        getattr(adapter, "snapshot_state", None)
    )
    return {
        "protocol": "agentrel/v1",
        "output": True,
        "trajectory": bool(getattr(adapter, "emits_spans", True)),
        "state": stateful,
        "reset": stateful,
    }
