"""Execution slots for agents whose sandbox cannot be split per session (ADR-0023).

An agent version may declare `adapter_config.concurrency: {limit, group}`. Before an execution
talks to such an agent it takes one of `limit` slots: a PostgreSQL session-level advisory lock
on (group key, slot number), held on its own connection for as long as the execution runs. The
lock lives in the database, so the limit holds across worker threads and processes, and it is
released when the connection ends, also when a worker dies mid-execution.

No free slot is not a failure: the job goes back to the queue (`queue.Deferred`) without using
an attempt.
"""

import hashlib
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

from sqlalchemy import text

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
    group = spec.group or f"agent:{agent_id}"
    key = group_key(workspace_id, group)
    conn = get_engine().connect()
    held: int | None = None
    try:
        for slot in range(spec.limit):
            if conn.execute(text("SELECT pg_try_advisory_lock(:k, :s)"), {"k": key, "s": slot}).scalar():
                held = slot
                break
        conn.commit()  # end the implicit transaction; the session-level lock stays
        if held is None:
            raise Deferred(f"all {spec.limit} execution slot(s) of '{group}' are in use", RETRY_AFTER_S)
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
