"""A test that hangs fails with its name (tests/support/waits.py), so that a CI job ends and says which."""

import signal
import threading
import time

import pytest

from tests.support import waits


def test_what_does_not_end_is_ended_and_named():
    began = time.monotonic()
    with (
        pytest.raises(pytest.fail.Exception, match=r"some_test did not end within 0\.05 s"),
        waits.at_most(0.05, "some_test"),
    ):
        threading.Event().wait(10)
    assert time.monotonic() - began < 5


def test_what_ends_in_time_is_left_alone():
    with waits.at_most(0.05, "some_test"):
        pass
    time.sleep(0.1)


def test_each_test_has_the_limit():
    """The hooks of conftest.py set it, and not each test for itself."""
    left, _ = signal.getitimer(signal.ITIMER_REAL)
    assert waits.TEST_S - 60 < left <= waits.TEST_S
