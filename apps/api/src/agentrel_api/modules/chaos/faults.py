"""Fault model for the Chaos Lab (§23, ADR-0013).

A scenario (or a chaos run) declares faults; each fault names a *target*:

- `agent`   the platform's own transport to the agent (injected in the adapter, no cooperation
            from the agent needed)
- `worker`  the platform worker executing the case (simulated crash after the agent call)
- anything else is a *service target* inside the agent's sandbox backend (e.g.
  `refund-service`). Service faults are installed through the adapter's `faults` endpoint and
  only for targets the agent version explicitly declares (`adapter_config.faults.targets`).

Faults never touch anything that is not an explicitly configured test target.
"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

FaultType = Literal[
    "http_error",
    "connection_timeout",
    "read_timeout",
    "network_interruption",
    "slow_response",
    "wait_for_others",
    "malformed_response",
    "missing_fields",
    "duplicate_delivery",
    "partial_success",
    "timeout_after_commit",
    "approval_timeout",
    "duplicate_request",
    "worker_interruption",
]

# What each fault does, per target kind. Used for validation, the API catalog and the docs.
SERVICE_FAULTS: dict[str, str] = {
    "http_error": "The service answers with `status_code` (default 503) without processing the request.",
    "read_timeout": "The service does not answer within the caller's timeout; nothing is committed.",
    "slow_response": "The service waits `delay_ms` (default 1500) and then processes the request normally.",
    "wait_for_others": "The service holds a request until `wait_for` conversations (default 2) have sent "
    "one, then processes them together, so all of them checked before any of them wrote. After "
    "`delay_ms` (default 2000) it goes on without the others.",
    "malformed_response": "The request is processed (writes commit) but the body is not valid JSON.",
    "missing_fields": "The request is processed but `fields` (default [status]) are removed from "
    "the response.",
    "duplicate_delivery": "The request is delivered to the service twice (a retrying proxy); the second "
    "answer is returned.",
    "partial_success": "The request is processed and committed, then the service answers with "
    "`status_code` (default 500).",
    "timeout_after_commit": "The request is processed and committed, then the answer is delayed past the "
    "caller's timeout.",
    "approval_timeout": "Approval requests are recorded but the approver never decides "
    "(status stays pending).",
}
AGENT_FAULTS: dict[str, str] = {
    "http_error": "The platform receives `status_code` (default 503) instead of calling the agent.",
    "connection_timeout": "Connecting to the agent times out; the request is never sent (safe to retry).",
    "network_interruption": "The request reaches the agent and is processed, then the connection drops "
    "before the answer arrives.",
    "read_timeout": "The request reaches the agent and is processed, then the answer never arrives.",
    "slow_response": "The agent's answer is delayed by `delay_ms` (default 1500).",
    "malformed_response": "The agent is called, but the platform receives a body that is not valid JSON.",
    "duplicate_request": "The same turn is sent to the agent twice (a client retry); the second "
    "answer is used.",
}
WORKER_FAULTS: dict[str, str] = {
    "worker_interruption": "The worker crashes after the agent call, before anything is persisted; the "
    "job is retried in a fresh sandbox.",
}
NETWORK_ONLY = {"connection_timeout", "network_interruption"}


class FaultMatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] | None = None
    path: str | None = Field(default=None, max_length=200, pattern=r"^/[A-Za-z0-9_\-/{}.*]*$")
    turn: int | None = Field(default=None, ge=0, le=49)  # agent target only


class FaultSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: str = Field(pattern=r"^[a-z][a-z0-9\-]{0,63}$")
    type: FaultType
    status_code: int | None = Field(default=None, ge=400, le=599)
    delay_ms: int | None = Field(default=None, ge=0, le=120_000)
    fields: list[str] | None = Field(default=None, max_length=20)
    wait_for: int | None = Field(default=None, ge=2, le=10)  # wait_for_others
    occurrences: int | None = Field(default=1, ge=0, le=100)  # 0/None = every matching request
    after: int = Field(default=0, ge=0, le=100)  # let the first N matching requests through
    match: FaultMatch = Field(default_factory=FaultMatch)
    description: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _check(self) -> "FaultSpec":
        kind = target_kind(self.target)
        allowed = {"agent": AGENT_FAULTS, "worker": WORKER_FAULTS, "service": SERVICE_FAULTS}[kind]
        if self.type not in allowed:
            if kind == "service" and self.type in NETWORK_ONLY:
                raise ValueError(
                    f"{self.type} on a service target needs a network-level proxy (e.g. Toxiproxy), "
                    "which is not implemented; use target 'agent' or an HTTP-level fault"
                )
            raise ValueError(f"fault type {self.type!r} is not supported for {kind} target {self.target!r}")
        if self.type == "wait_for_others":
            if "occurrences" not in self.model_fields_set:
                self.occurrences = 0  # it has to see every request to know who is there
            elif self.occurrences:
                raise ValueError("wait_for_others holds every matching request; leave `occurrences` out")
        elif self.wait_for is not None:
            raise ValueError("wait_for applies only to wait_for_others")
        if self.match.turn is not None and kind != "agent":
            raise ValueError("match.turn applies only to the agent target")
        if kind == "agent" and (self.match.method or self.match.path):
            raise ValueError("match.method/path apply only to service targets")
        return self

    def wire(self) -> dict[str, Any]:
        """Rule as sent to a sandbox backend's faults endpoint."""
        return self.model_dump(exclude={"description"}, exclude_none=True)


def target_kind(target: str) -> Literal["agent", "worker", "service"]:
    if target == "agent":
        return "agent"
    if target == "worker":
        return "worker"
    return "service"


def catalog() -> dict[str, Any]:
    return {
        "targets": {
            "agent": {"faults": AGENT_FAULTS, "requires": "nothing: injected in the platform adapter"},
            "worker": {"faults": WORKER_FAULTS, "requires": "nothing: injected in the platform worker"},
            "service": {
                "faults": SERVICE_FAULTS,
                "requires": "the agent version declares the target under adapter_config.faults.targets "
                "and exposes a sandbox faults endpoint",
            },
        },
        "not_implemented": {
            "network faults on service targets": "connection_timeout / network_interruption between the "
            "agent and its services need a TCP proxy such as Toxiproxy; not implemented",
        },
    }


def parse_faults(raw: list[dict[str, Any]] | None) -> list[FaultSpec]:
    """Case snapshots tag each fault with its `source` (scenario | run); not part of the spec."""
    return [FaultSpec.model_validate({k: v for k, v in f.items() if k != "source"}) for f in raw or []]
