"""Reading a trace while it grows: every ingest is a revision of the trace, and a paged read stays
on the revision it started from, so spans that arrive meanwhile (even ones that started earlier)
neither shift its pages nor slip into it."""

import secrets
import threading
from datetime import UTC, datetime, timedelta

import pytest
from agentrel_cli.client import ApiError

from tests.support.waits import WAIT_S

pytestmark = pytest.mark.integration

T0 = datetime.now(UTC) - timedelta(hours=1)


def _span(tid, n, parent=None, kind="tool"):
    at = T0 + timedelta(seconds=n)
    return {
        "trace_id": tid,
        "span_id": f"{n:016x}",
        "parent_span_id": parent,
        "name": f"step-{n}",
        "kind": kind,
        "status": "ok",
        "start_time": at.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "end_time": (at + timedelta(milliseconds=5)).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
    }


def _ingest(api, tid, numbers, root=False):
    spans = [_span(tid, n, parent=None if root and n == numbers[0] else f"{0:016x}") for n in numbers]
    api.post("/traces/ingest", {"spans": spans})


def _read(api, tid, limit, **params):
    pages, cursor = [], None
    while True:
        q = {"limit": limit, **params}
        if cursor:
            q["span_cursor"] = cursor
        page = api.get(f"/traces/{tid}", params=q)
        pages.append(page)
        cursor = page["next_span_cursor"]
        if not cursor:
            return pages


def test_each_ingest_is_a_revision_and_spans_carry_theirs(api):
    tid = secrets.token_hex(16)
    _ingest(api, tid, [0, 10, 20], root=True)
    _ingest(api, tid, [5, 30])
    t = api.get(f"/traces/{tid}")
    assert t["revision"] == t["current_revision"] == 2 and t["revision_span_count"] == 5
    by_id = {s["span_id"]: s["revision"] for s in t["spans"]}
    assert by_id == {f"{n:016x}": r for n, r in ((0, 1), (10, 1), (20, 1), (5, 2), (30, 2))}
    # a span sent again keeps the revision it first arrived in
    _ingest(api, tid, [10])
    assert {s["span_id"]: s["revision"] for s in api.get(f"/traces/{tid}")["spans"]}[f"{10:016x}"] == 1


def test_a_paged_read_stays_on_its_revision(api):
    tid = secrets.token_hex(16)
    _ingest(api, tid, list(range(0, 100, 10)), root=True)  # revision 1: 0, 10, … 90
    first = api.get(f"/traces/{tid}", params={"limit": 4})
    assert first["revision"] == 1 and [s["span_id"] for s in first["spans"]] == [
        f"{n:016x}" for n in (0, 10, 20, 30)
    ]
    # meanwhile: spans before the cursor, inside the next page, and after the end
    _ingest(api, tid, [5, 35, 45, 200])
    rest, cursor = [], first["next_span_cursor"]
    while cursor:
        page = api.get(f"/traces/{tid}", params={"limit": 4, "span_cursor": cursor})
        assert page["revision"] == 1 and page["current_revision"] == 2
        rest += [s["span_id"] for s in page["spans"]]
        cursor = page["next_span_cursor"]
    assert rest == [f"{n:016x}" for n in range(40, 100, 10)]  # revision 1 only, none twice
    # a new read opens the newest revision with everything in start order
    latest = [s["span_id"] for p in _read(api, tid, 4) for s in p["spans"]]
    assert latest == [f"{n:016x}" for n in sorted([*range(0, 100, 10), 5, 35, 45, 200])]


def test_a_read_can_name_its_revision(api):
    tid = secrets.token_hex(16)
    _ingest(api, tid, [0, 10], root=True)
    _ingest(api, tid, [20])
    old = api.get(f"/traces/{tid}", params={"revision": 1})
    assert [s["span_id"] for s in old["spans"]] == [f"{0:016x}", f"{10:016x}"]
    assert old["revision_span_count"] == 2 and old["span_count"] == 3
    for bad in ({"revision": 3}, {"revision": -1}, {"span_cursor": "not-a-cursor"}):
        with pytest.raises(ApiError) as e:
            api.get(f"/traces/{tid}", params=bad)
        assert e.value.status in (400, 422)


def test_concurrent_ingests_of_one_trace_take_revisions_in_turn(client, api):
    tid = secrets.token_hex(16)
    errors: list[BaseException] = []
    start = threading.Barrier(8, timeout=WAIT_S)

    def send(i):
        try:
            start.wait()
            _ingest(api, tid, [i * 10 + 1, i * 10 + 2], root=i == 0)
        except BaseException as exc:  # noqa: BLE001 - reported below
            errors.append(exc)

    threads = [threading.Thread(target=send, args=(i,)) for i in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert not errors, errors
    t = api.get(f"/traces/{tid}")
    assert t["revision"] == 8 and t["span_count"] == 16
    # each batch got one revision of its own, both of its spans together
    revs: dict[int, set[int]] = {}
    for s in t["spans"]:
        revs.setdefault(int(s["span_id"], 16) // 10, set()).add(s["revision"])
    assert all(len(r) == 1 for r in revs.values())
    assert sorted(r.pop() for r in revs.values()) == list(range(1, 9))


def _together(*batches):
    """Send the batches at the same moment, one thread each; the errors they raised."""
    errors: list[BaseException] = []
    start = threading.Barrier(len(batches), timeout=WAIT_S)

    def send(fn):
        try:
            start.wait()
            fn()
        except BaseException as exc:  # noqa: BLE001 - reported by the caller
            errors.append(exc)

    threads = [threading.Thread(target=send, args=(b,)) for b in batches]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    return errors


def _batch(api, items):
    """One ingest of several traces: items are (trace_id, span number, session or None)."""
    spans = []
    for tid, n, session in items:
        s = _span(tid, n)
        if session:
            s["attributes"] = {"session.id": session}
        spans.append(s)
    return lambda: api.post("/traces/ingest", {"spans": spans})


def test_batches_naming_the_same_traces_in_opposite_order_do_not_deadlock(api):
    for round_ in range(5):
        a, b = secrets.token_hex(16), secrets.token_hex(16)
        errors = _together(
            _batch(api, [(a, 1, None), (b, 2, None)]), _batch(api, [(b, 3, None), (a, 4, None)])
        )
        assert not errors, (round_, errors)
        for tid in (a, b):
            t = api.get(f"/traces/{tid}")
            assert t["revision"] == 2 and t["span_count"] == 2


def test_batches_whose_traces_share_sessions_in_opposite_order_do_not_deadlock(api):
    for round_ in range(5):
        s1, s2 = f"s1-{secrets.token_hex(4)}", f"s2-{secrets.token_hex(4)}"
        # each batch's traces in trace-id order touch the two sessions in opposite order
        a1, a2 = sorted(secrets.token_hex(16) for _ in range(2))
        b1, b2 = sorted(secrets.token_hex(16) for _ in range(2))
        errors = _together(_batch(api, [(a1, 1, s2), (a2, 2, s1)]), _batch(api, [(b1, 3, s1), (b2, 4, s2)]))
        assert not errors, (round_, errors)
        for s in (s1, s2):
            assert api.get(f"/sessions/{s}")["trace_count"] == 2
