"""How long an execution waits for spans the agent exports itself (`trace.source: ingest`)."""

import asyncio
import time

from agentrel_api.modules.evaluations.engine import wait_for_ingested


def _source(arrivals: list[tuple[float, int]]):
    """Spans that arrive over time: (seconds after the start, how many have arrived by then)."""
    start = time.monotonic()

    async def ingested(trace_id: str) -> list[dict]:
        elapsed = time.monotonic() - start
        n = max((count for at, count in arrivals if at <= elapsed), default=0)
        return [{"span_id": str(i)} for i in range(n)]

    return ingested


def _wait(arrivals, wait_s=2.0, quiet_s=0.3):
    t0 = time.monotonic()
    spans = asyncio.run(wait_for_ingested(_source(arrivals), "t", wait_s, quiet_s, poll_s=0.02))
    return len(spans), time.monotonic() - t0


def test_waits_for_the_first_spans_then_stops_once_they_go_quiet():
    n, took = _wait([(0.2, 3), (0.4, 5)])
    assert n == 5 and 0.6 <= took < 1.2  # the last arrival at 0.4 s, then 0.3 s of quiet


def test_nothing_arriving_waits_the_whole_time_and_returns_nothing():
    n, took = _wait([], wait_s=0.5)
    assert n == 0 and 0.5 <= took < 0.8


def test_spans_still_arriving_at_the_deadline_are_returned_as_they_are():
    n, took = _wait([(0.1 * i, i) for i in range(1, 40)], wait_s=0.5)
    assert 3 <= n <= 6 and took < 0.8


def test_no_reader_means_no_spans():
    assert asyncio.run(wait_for_ingested(None, "t", 1, 0.1)) == []


def _tree(arrivals: list[tuple[float, list[dict]]]):
    start = time.monotonic()

    async def ingested(trace_id: str) -> list[dict]:
        elapsed = time.monotonic() - start
        return [s for at, batch in arrivals if at <= elapsed for s in batch]

    return ingested


def test_stops_as_soon_as_every_turn_has_the_agents_span_and_no_parent_is_missing():
    child = {"span_id": "c1", "parent_span_id": "a1"}  # ends first, exported first
    agent_root_1 = {"span_id": "a1", "parent_span_id": "turn1"}
    agent_root_2 = {"span_id": "a2", "parent_span_id": "turn2"}
    source = _tree([(0.1, [child]), (0.3, [agent_root_1]), (0.5, [agent_root_2])])
    t0 = time.monotonic()
    spans = asyncio.run(
        wait_for_ingested(
            source, "t", 5, 4, turn_ids=["turn1", "turn2"], known_ids={"root", "turn1", "turn2"}, poll_s=0.02
        )
    )
    assert len(spans) == 3 and time.monotonic() - t0 < 1  # not the 4 s quiet period


def test_a_missing_parent_keeps_waiting_for_the_rest_of_the_turn():
    orphan = {"span_id": "c1", "parent_span_id": "a1"}  # its parent is in the next batch
    other_turn = {"span_id": "a2", "parent_span_id": "turn2"}
    turn1_root = {"span_id": "a1", "parent_span_id": "turn1"}
    source = _tree([(0.05, [orphan, other_turn]), (0.6, [turn1_root])])
    t0 = time.monotonic()
    spans = asyncio.run(
        wait_for_ingested(
            source, "t", 5, 4, turn_ids=["turn1", "turn2"], known_ids={"turn1", "turn2"}, poll_s=0.02
        )
    )
    assert len(spans) == 3 and 0.6 <= time.monotonic() - t0 < 1.2


def test_another_programs_part_is_waited_for_until_no_parent_is_missing():
    """The caller's part is whole long before the other program is done with the work it was given."""
    caller = {"span_id": "a1", "parent_span_id": "turn1"}
    begun = {"span_id": "c1", "parent_span_id": "b1"}  # the other program's own span is still open
    source = _tree([(0.05, [caller]), (0.1, [begun]), (0.9, [{"span_id": "b1", "parent_span_id": "a1"}])])

    t0 = time.monotonic()
    spans = asyncio.run(
        wait_for_ingested(
            source, "t", 5, 0.3, turn_ids=["turn1"], known_ids={"turn1"}, several=True, poll_s=0.02
        )
    )
    assert len(spans) == 3 and 1.1 <= time.monotonic() - t0 < 1.7  # the last arrival, then the quiet time


def test_a_parent_that_never_comes_does_not_hold_a_test_for_ever():
    source = _tree([(0.05, [{"span_id": "c1", "parent_span_id": "gone"}])])
    t0 = time.monotonic()
    spans = asyncio.run(wait_for_ingested(source, "t", 0.6, 0.1, several=True, poll_s=0.02))
    assert len(spans) == 1 and 0.6 <= time.monotonic() - t0 < 1
