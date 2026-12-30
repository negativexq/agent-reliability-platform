"""How many calls are under way at once (ADR-0072).

A tool that hangs holds each call until its `timeout_s` is over, and agents go on calling. Without a limit
those calls take the memory and the open files that every other call needs. So a call for which there is no
room is refused at once, before anything is decided or counted: the agent hears that it was not made.

Two limits: one for each tool server, so that one that hangs does not take the room of the others, and one
for the gateway.
"""

import contextlib
import logging
import resource
import time
from collections import Counter
from collections.abc import Iterator, Mapping

log = logging.getLogger("agentrel_gateway")
OWN = "gateway"  # the tools that the gateway answers itself, and those it does not have
TOLD_EVERY_S = 60.0
FILES = 65_536
FILES_A_CALL = 3  # the agent's connection, the tool's, and what is written down meanwhile
FILES_BESIDE = 100


class Room:
    def __init__(self, all_calls: int, each: Mapping[str, int]):
        self.all, self.each = all_calls, each
        self.under_way: Counter[str] = Counter()
        self.told: dict[str, float] = {}

    def full(self, server: str) -> str | None:
        """What has no room left, in words for the agent. None: the call can be made."""
        if self.under_way[server] >= self.each.get(server, self.all):
            who, limit = f"tool server {server}", self.each.get(server, self.all)
        elif self.under_way.total() >= self.all:
            who, limit = "gateway", self.all
        else:
            return None
        if time.monotonic() - self.told.get(who, -TOLD_EVERY_S) >= TOLD_EVERY_S:
            self.told[who] = time.monotonic()
            log.warning(
                "the %s has %d calls under way, which is its `max_calls`: more are refused", who, limit
            )
        return f"the {who} has as many calls under way as it takes: this call was not made, try again shortly"

    @contextlib.contextmanager
    def taken(self, server: str) -> Iterator[None]:
        self.under_way[server] += 1
        try:
            yield
        finally:
            self.under_way[server] -= 1


def allow_files(calls: int) -> None:
    """A process may open more files than it is given at first: many systems start it with 1,024, or 256, for
    the sake of old programs, and let it ask for more."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    want = FILES if hard == resource.RLIM_INFINITY else min(FILES, hard)
    if soft != resource.RLIM_INFINITY and soft < want:
        with contextlib.suppress(OSError, ValueError):
            resource.setrlimit(resource.RLIMIT_NOFILE, (want, hard))
            soft = want
    need = calls * FILES_A_CALL + FILES_BESIDE
    if soft != resource.RLIM_INFINITY and soft < need:
        log.warning(
            "this process may open %d files, and %d calls at once can need %d: allow it more (`ulimit -n`), "
            "or lower `max_calls`",
            soft,
            calls,
            need,
        )
