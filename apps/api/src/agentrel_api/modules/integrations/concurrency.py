"""Execution slots for agents whose sandbox cannot be split per session (ADR-0023).

An agent version may declare `adapter_config.concurrency: {limit, group}`. Before an execution
talks to such an agent it takes one of `limit` slots: a PostgreSQL session-level advisory lock
on (group key, slot number), held on its own connection for as long as the execution runs. The
lock lives in the database, so the limit holds across worker threads and processes, and it is
released when the connection ends, also when a worker dies mid-execution.

No free slot is not a failure: the job goes back to the queue (`queue.Deferred`) without using
an attempt.

A group has one limit: it describes the sandbox, not a version. A version that declares another
limit for a group in use is refused when it is created (`check_group_limit`), and a slot honours
the smallest limit any version declared for its group, so versions registered before that check
cannot run more executions at once than the strictest of them allows.
"""

import hashlib
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, text
from sqlalchemy.orm import Session

from agentrel_api.core.db import get_engine
from agentrel_api.modules.integrations.http_adapter import ConcurrencyConfig
from agentrel_api.workers.queue import Deferred

log = logging.getLogger("agentrel.concurrency")

RETRY_AFTER_S = 2.0


def concurrency_of(adapter_config: dict[str, Any]) -> ConcurrencyConfig | None:
    raw = adapter_config.get("concurrency")
    return ConcurrencyConfig.model_validate(raw) if raw else None


def group_key(workspace_id: UUID, group: str) -> int:
    """A signed 32-bit key for the group, scoped to the workspace."""
    digest = hashlib.sha256(f"{workspace_id}:{group}".encode()).digest()
    return int.from_bytes(digest[:4], "big", signed=True)


def group_of(agent_id: UUID | str, spec: ConcurrencyConfig) -> str:
    return spec.group or f"agent:{agent_id}"


_DECLARED = text(
    "SELECT agent_id, version, adapter_config->'concurrency' AS c FROM agent_versions "
    "WHERE workspace_id = :w AND jsonb_typeof(adapter_config->'concurrency') = 'object'"
)


def declared_limits(db: Session | Connection, workspace_id: UUID, group: str) -> dict[int, list[str]]:
    """The limits the workspace's versions declare for `group`: limit -> versions."""
    out: dict[int, list[str]] = {}
    for agent_id, version, raw in db.execute(_DECLARED, {"w": workspace_id}):
        try:
            spec = ConcurrencyConfig.model_validate(raw)
        except ValueError:
            continue
        if group_of(agent_id, spec) == group:
            out.setdefault(spec.limit, []).append(version)
    return out


def check_group_limit(
    db: Session, workspace_id: UUID, agent_id: UUID, adapter_config: dict[str, Any]
) -> None:
    """Raises ValueError when the config declares another limit for a group already in use."""
    spec = concurrency_of(adapter_config)
    if spec is None:
        return
    group = group_of(agent_id, spec)
    other = {n: v for n, v in declared_limits(db, workspace_id, group).items() if n != spec.limit}
    if other:
        held = ", ".join(f"{n} ({', '.join(sorted(v)[:5])})" for n, v in sorted(other.items()))
        raise ValueError(
            f"concurrency group '{group}' already has limit {held}: the versions in a group share one "
            f"sandbox and one limit. Declare limit {min(other)}, or name a new group for a new sandbox"
        )


@contextmanager
def execution_slot(
    workspace_id: UUID, agent_id: UUID, adapter_config: dict[str, Any]
) -> Iterator[int | None]:
    """Holds a slot for the duration of the block, or raises `Deferred` when all are taken.
    Yields the slot number, or None when the agent declares no limit."""
    spec = concurrency_of(adapter_config)
    if spec is None:
        yield None
        return
    group = group_of(agent_id, spec)
    key = group_key(workspace_id, group)
    conn = get_engine().connect()
    held: int | None = None
    try:
        # the strictest limit declared for the group: a version with a larger one must not take
        # slots a version with a smaller one counts on being free
        limit = min([spec.limit, *declared_limits(conn, workspace_id, group)])
        for slot in range(limit):
            if conn.execute(text("SELECT pg_try_advisory_lock(:k, :s)"), {"k": key, "s": slot}).scalar():
                held = slot
                break
        conn.commit()  # end the implicit transaction; the session-level lock stays
        if held is None:
            raise Deferred(f"all {limit} execution slot(s) of '{group}' are in use", RETRY_AFTER_S)
        yield held
    finally:
        if held is not None:
            try:
                conn.execute(text("SELECT pg_advisory_unlock(:k, :s)"), {"k": key, "s": held})
                conn.commit()
            except Exception:  # noqa: BLE001 - never return a connection that may still hold it
                log.exception("releasing execution slot failed; dropping the connection")
                conn.invalidate()
        conn.close()
