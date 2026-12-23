"""Sends the records to the platform, in the background and in order."""

import asyncio
import contextlib
import logging
import time
import uuid
from collections import deque
from typing import Any

import httpx

log = logging.getLogger("agentrel_model_proxy")
BATCH = 200
MAX_SETS = 1000  # of tool definitions, waiting to be sent
# seconds between reports without records: a check that ends waits for up to two of them
BEAT, IDLE_BEAT, BUSY = 0.5, 2.0, 30.0


class _Bare(dict[str, Any]):
    """The outline of a record the platform refused."""


class Full(Exception):
    """No room for another record."""


class Recorder:
    """Holds records in memory until the platform has them. When it is full the proxy stops
    forwarding: a request that leaves no record would later look like one that was never made.

    It also reports when there is nothing new, with the time the platform gave in its last answer:
    everything received before that time has been delivered. A check waits for this. A proxy that
    crashed with records it had not sent never says it, so that check gives no verdict."""

    def __init__(
        self,
        url: str,
        key: str,
        *,
        holds_key: bool = False,
        limit: int = 10_000,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.limit = limit
        self.queue: deque[dict[str, Any]] = deque()
        self.tool_sets: dict[str, list[dict[str, Any]]] = {}  # not sent yet
        self._sent_sets: set[str] = set()
        self._size = BATCH  # smaller while the platform refuses what is in a batch
        self.refused = 0
        self.lost = False  # a record the platform refused in every form
        self.problem: str | None = None
        self.instance = str(uuid.uuid4())
        self.holds_key = holds_key
        self._told: str | None = None  # the platform's time in its last answer
        self._active = 0.0
        self._wake = asyncio.Event()
        self._http = httpx.AsyncClient(
            base_url=url.rstrip("/"),
            headers={"Authorization": f"Bearer {key}"},
            timeout=10,
            transport=transport,
        )

    def add(self, record: dict[str, Any]) -> None:
        if len(self.queue) >= self.limit or len(self.tool_sets) >= MAX_SETS:
            raise Full
        tools, digest = record.pop("tools", []), record.get("tool_set")
        if digest and digest not in self._sent_sets:
            self.tool_sets[digest] = tools
        self.queue.append(record)
        self._active = time.monotonic()
        self._wake.set()

    async def flush(self, closing: bool = False) -> bool:
        """Sends what is waiting, and how far the records are complete; False when the platform
        did not take it."""
        while True:
            # tool definitions go one set at a time (they can be large), before what refers to them
            tool_set = next(iter(self.tool_sets.items()), None)
            hold = len(self.tool_sets) > 1 or (tool_set is not None and self._size < BATCH)
            batch = [] if hold else [self.queue[i] for i in range(min(self._size, len(self.queue)))]
            last = len(batch) == len(self.queue) and len(self.tool_sets) <= 1 and not self.lost
            report = {
                "instance": self.instance,
                "holds_key": self.holds_key,
                "requests": batch,
                "tool_sets": [{"digest": tool_set[0], "tools": tool_set[1]}] if tool_set else [],
                "complete_to": self._told if last else None,
                "closing": closing and last,
            }
            try:
                r = await self._http.post("/api/v1/model-requests", json=report)
                r.raise_for_status()
                now = str(r.json()["now"])
            except (ValueError, KeyError, TypeError):
                self.problem = "the platform's answer was not understood"
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                self.problem = f"the platform answered HTTP {status}"
                if status in (400, 413, 422) and (batch or tool_set):
                    self._narrow(batch, tool_set[0] if tool_set else None, status)
                    continue
            except httpx.HTTPError as exc:
                self.problem = f"the platform is unreachable ({type(exc).__name__})"
            else:
                self.problem, self._told, self._size = None, now, min(self._size * 2, BATCH)
                for _ in batch:
                    self.queue.popleft()
                if tool_set:
                    del self.tool_sets[tool_set[0]]
                    if len(self._sent_sets) >= 10_000:
                        self._sent_sets.clear()  # sending one again does no harm
                    self._sent_sets.add(tool_set[0])
                if self.queue or self.tool_sets:
                    continue
                return True
            log.warning("records not sent: %s; %d waiting", self.problem, len(self.queue))
            return False

    def _narrow(self, batch: list[dict[str, Any]], tool_set: str | None, status: int) -> None:
        """The platform will never take this batch, and the ones behind it must not wait for it.
        Smaller batches find the record; it is then sent as what is certain about it, with a gap
        where its content was, so that a check gives no verdict instead of a wrong one."""
        if tool_set is not None and batch:
            self._size = min(self._size, BATCH // 2)  # the definitions alone first
        elif tool_set is not None:
            log.error("the platform refused a set of tool definitions (HTTP %d)", status)
            self.refused += 1
            del self.tool_sets[tool_set]
            for r in self.queue:
                if r.get("tool_set") == tool_set:
                    r["tool_set"] = None  # its tools could not be told
            self._size = BATCH
        elif len(batch) > 1:
            self._size = len(batch) // 2
        elif not isinstance(batch[0], _Bare):
            log.error("the platform refused a record (HTTP %d); sent without its content", status)
            self.refused += 1
            self.queue[0] = _Bare(
                {k: batch[0].get(k) for k in ("id", "sent_at", "trace_id", "span_id", "kind", "bytes")}
                | {"path": "", "not_searched": f"the platform refused the record (HTTP {status})"}
            )
        else:
            log.error("a record was lost: the platform refused even its outline (HTTP %d)", status)
            self.lost = True  # from here on nothing is reported as complete
            self.queue.popleft()

    async def run(self) -> None:
        wait = 0.5
        while True:
            busy = time.monotonic() - self._active < BUSY
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), BEAT if busy else IDLE_BEAT)
            self._wake.clear()
            if await self.flush():
                wait = 0.5
            else:  # the platform drops a record it already has, so sending one twice is safe
                await asyncio.sleep(wait)
                wait = min(wait * 2, 10)
                self._wake.set()

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self.flush(closing=True), 5)
        if self.queue:
            log.error("stopped with %d records not sent", len(self.queue))
        await self._http.aclose()
