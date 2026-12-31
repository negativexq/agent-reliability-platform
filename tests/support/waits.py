"""No test waits for ever. One that hung kept a CI job for six hours, and the log did not say which it was."""

import asyncio
import signal
from collections.abc import Awaitable, Iterator
from contextlib import contextmanager

import pytest

WAIT_S = 30.0  # for one event: long for a busy machine, and short for the person who reads the log
TEST_S = 300.0  # for each of the setup, the test and its teardown, whatever they wait for


async def soon[T](what: Awaitable[T]) -> T:
    """What a test waits for, such as an event that another task sets."""
    return await asyncio.wait_for(what, WAIT_S)


@contextmanager
def at_most(seconds: float, name: str) -> Iterator[None]:
    """The test fails where it stands after so long, also while it waits for a lock, a process or the
    database, and the others go on. Only in the main thread, which is where pytest runs them."""

    def end(*_: object) -> None:
        pytest.fail(f"{name} did not end within {seconds:g} s")

    before = signal.signal(signal.SIGALRM, end)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)
