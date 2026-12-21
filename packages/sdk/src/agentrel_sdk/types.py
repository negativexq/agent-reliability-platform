from dataclasses import dataclass, field
from typing import Any


@dataclass
class AgentRequest:
    message: str
    session_id: str
    turn_index: int = 0
    history: list[dict[str, str]] = field(default_factory=list)
    input: dict[str, Any] = field(default_factory=dict)
    # the sandbox (`reset` / `snapshot_state` id) this conversation works on. The session's own,
    # unless a scenario runs several conversations at once: keep test data under this id
    sandbox_id: str = ""

    def __post_init__(self) -> None:
        self.sandbox_id = self.sandbox_id or self.session_id


@dataclass
class ExecutionContext:
    trace_id: str
    parent_span_id: str | None
    config: dict[str, Any] = field(default_factory=dict)  # the agent version's agent_config


@dataclass
class AgentResponse:
    output: str
    structured: Any = None
