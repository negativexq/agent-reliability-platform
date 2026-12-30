"""What the gateway says at its start about the tools whose work it cannot tell apart from an answer: which
record is not read, and for which tools any good answer is a yes (docs/adr/0065). Each over HTTP and MCP."""

import asyncio

import pytest
from agentrel_guardrails import receipts as rc
from parcels import SHIPMENT, looks, parcels

ORDER = {"answer": {"field": "order.address", "done": ["{address}"]}}
FIELD_IT_LACKS = {"answer": {"field": "shipment.address", "done": ["{address}"]}}
LOOK_AT_ORDER = {**SHIPMENT, "tool": "lookup_order"}
FOUND_ONLY = {k: v for k, v in SHIPMENT.items() if k != "status"}
BY_CODE = {"tool": "lookup_shipment", "args": {"order_id": "order_id"}, "status_code": {"done": [200]}}
QUIET = {"remove_person": {"answer": {"field": "removed", "done": ["true"]}}}  # so that it is not in a line

NONE = {"tools": [], "not_labelled": [], "first_not_said": []}

both = pytest.mark.parametrize("over", ["http", "mcp"])


def lines(caplog, tool="change_address"):
    """The warnings about what counts as done that name the tool: by any answer, and by its own."""
    said = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    any_answer = [m for m in said if m.startswith("any good answer counts") and tool in m]
    own_answer = [m for m in said if m.startswith("once the answer of") and tool in m]
    return any_answer, own_answer


@both
@pytest.mark.parametrize(
    ("change", "says"),
    [
        # the settings of scripts/perf/label_check.py
        ({**ORDER, "reconcile": LOOK_AT_ORDER}, "own"),
        ({**ORDER, "reconcile": SHIPMENT}, "own"),
        ({**FIELD_IT_LACKS, "reconcile": SHIPMENT}, "own"),
        ({"reconcile": looks()}, None),
        # written down, so somebody has thought of it
        ({**ORDER, "reconcile": {**SHIPMENT, "decides": False}}, None),
        ({**ORDER, "reconcile": looks()}, None),
        (ORDER, None),
        # without `answer`
        ({}, "any"),
        ({"reconcile": SHIPMENT}, "any, not read"),
        ({"reconcile": FOUND_ONLY}, "any, not read"),  # it could not decide, and is not read either
        ({"reconcile": {**SHIPMENT, "decides": False}}, "any"),
    ],
)
def test_each_setting_is_named_once_or_not_at_all(tmp_path, monkeypatch, caplog, over, change, says):
    parcels(tmp_path, monkeypatch, over, {"change_address": change, **QUIET})
    any_answer, own_answer = lines(caplog)
    assert (len(any_answer), len(own_answer)) == {None: (0, 0), "own": (0, 1)}.get(says, (1, 0))
    if any_answer:
        assert ("is not read then: change_address" in any_answer[0]) is (says == "any, not read")
    if own_answer:
        assert "`decides: true`" in own_answer[0]


@both
def test_one_line_names_all_tools_of_a_kind_and_only_the_records_that_are_not_read(
    tmp_path, monkeypatch, caplog, over
):
    parcels(tmp_path, monkeypatch, over, {"change_address": {"reconcile": SHIPMENT}})
    ((line,), own) = lines(caplog)
    assert not own and "for change_address, remove_person," in line
    assert line.endswith("is not read then: change_address")


@both
@pytest.mark.parametrize("labels", [["reads_private"], ["external_comms"], None])
def test_a_lookup_is_not_asked_for_a_proof_of_work(tmp_path, monkeypatch, caplog, over, labels):
    """`answer` and `decides` are refused for a GET route, so the line would ask for what cannot be written.
    An MCP tool has no method: only its labels say what it does."""
    parcels(tmp_path, monkeypatch, over, QUIET, {"lookup_badges": {"labels": labels}})
    any_answer, _ = lines(caplog, "lookup_badges")
    assert bool(any_answer) is (over == "mcp" and labels == ["external_comms"])


@pytest.mark.parametrize(
    ("change", "counts"),
    [
        ({**ORDER, "reconcile": BY_CODE}, (0, 1)),
        ({"reconcile": BY_CODE}, (1, 0)),
        ({"reconcile": {**BY_CODE, "decides": True}}, (0, 0)),
        ({**ORDER, "reconcile": {**BY_CODE, "decides": False}}, (0, 0)),
    ],
)
def test_a_record_that_says_it_with_its_http_status(tmp_path, monkeypatch, caplog, change, counts):
    parcels(tmp_path, monkeypatch, "http", {"change_address": change, **QUIET})  # an MCP tool has none
    assert tuple(map(len, lines(caplog))) == counts


@pytest.mark.parametrize("change", [{**ORDER, "reconcile": SHIPMENT}, {"reconcile": SHIPMENT}])
def test_a_route_without_labels_is_known_by_its_method(tmp_path, monkeypatch, caplog, change):
    parcels(tmp_path, monkeypatch, "http", {"change_address": change}, {"change_address": {"labels": None}})
    assert sum(map(len, lines(caplog))) == 1


# ------------------------------------------------------------------ what the platform is told


def told(gw):
    """What the gateway's next checkpoint says about it, as the platform reads it."""
    assert asyncio.run(gw.checkpoint())
    last = [r for r in gw.spool.pending(100)[0] if r.kind == "checkpoint"][-1]
    opened = rc.open_envelope(last.envelope, {"parcels-gw/1": gw.chain.key.public_key()})
    assert opened.model.work_not_shown is not None
    return opened.model.work_not_shown.model_dump()


@both
def test_every_checkpoint_names_the_tools_until_they_are_put_right(tmp_path, monkeypatch, over):
    """Also when there is none left: an empty list says something, a list that is not there does not."""
    first, _ = parcels(tmp_path, monkeypatch, over, {"change_address": {"reconcile": SHIPMENT}})
    assert told(first) == {**NONE, "tools": ["change_address", "remove_person"]}
    assert told(first)["tools"]  # not only in the first one
    decided, _ = parcels(tmp_path, monkeypatch, over, {"change_address": {"reconcile": looks()}})
    assert told(decided)["tools"] == ["remove_person"]
    both_right, _ = parcels(tmp_path, monkeypatch, over, {"change_address": {"reconcile": looks()}, **QUIET})
    assert told(both_right) == {**NONE, "first_not_said": ["change_address"]}


def test_a_tool_whose_answer_shows_it_is_not_named_whatever_its_record_does(tmp_path, monkeypatch):
    """The trap of the wrong record is a line in the log. In the list are those without any proof."""
    gw, _ = parcels(
        tmp_path, monkeypatch, "http", {"change_address": {**ORDER, "reconcile": SHIPMENT}, **QUIET}
    )
    assert told(gw)["tools"] == []


def test_an_mcp_tool_without_labels_is_not_known_to_change_something(tmp_path, monkeypatch):
    """Neither a yes nor a no. A route's method says it; and once a tool shows when its work is done, nobody
    has to know."""
    none = {t: {"labels": None} for t in ("change_address", "remove_person", "lookup_badges")}
    over_mcp, _ = parcels(tmp_path / "mcp", monkeypatch, "mcp", {"change_address": ORDER}, none)
    assert told(over_mcp) == {**NONE, "not_labelled": ["lookup_badges", "remove_person"]}
    over_http, _ = parcels(tmp_path / "http", monkeypatch, "http", {"change_address": ORDER}, none)
    assert told(over_http) == {**NONE, "tools": ["remove_person"]}


ELSEWHERE = {**LOOK_AT_ORDER, "status": {"field": "address", "done": ["{address}"]}}


@both
@pytest.mark.parametrize(
    ("change", "named"),
    [
        ({"reconcile": looks()}, True),
        ({**ORDER, "reconcile": looks()}, True),  # its own word is all there is
        ({"reconcile": {**looks(), "status": {**SHIPMENT["status"], "failed": ["lost"]}}}, True),
        ({"reconcile": {**SHIPMENT, "decides": True}}, False),  # it never says no: open, and not half done
        ({"reconcile": looks(), "first_record": ELSEWHERE}, False),
        ({"reconcile": looks(), "first_record": "same"}, False),  # somebody has thought of it
        ({**ORDER, "reconcile": SHIPMENT}, False),  # no record decides: the other line is about that
        (ORDER, False),
    ],
)
def test_the_tools_of_which_nobody_said_what_they_write_themselves(
    tmp_path, monkeypatch, caplog, over, change, named
):
    gw, _ = parcels(tmp_path, monkeypatch, over, {"change_address": change, **QUIET})
    assert told(gw)["first_not_said"] == (["change_address"] if named else [])
    line = [m for r in caplog.records if "`first_record: same`" in (m := r.getMessage())]
    assert len(line) == named and all("the work of change_address was" in m for m in line)


def test_a_status_page_that_can_say_no(tmp_path, monkeypatch):
    for codes, named in (({"done": [200]}, []), ({"done": [200], "failed": [409]}, ["change_address"])):
        page = {"reconcile": {**BY_CODE, "status_code": codes, "decides": True}}
        gw, _ = parcels(tmp_path, monkeypatch, "http", {"change_address": page, **QUIET})
        assert told(gw)["first_not_said"] == named


def test_a_tool_that_only_reads_writes_nothing(tmp_path, monkeypatch):
    """An MCP tool may have a `reconcile` that decides, whatever its labels say. A route may not."""
    look = {"tool": "lookup_directory", "args": {"person": "person"}, "found": "person", "decides": True}
    look["status"] = {"field": "active", "done": ["false"], "failed": ["true"]}
    gw, _ = parcels(tmp_path, monkeypatch, "mcp", {"lookup_badges": {"reconcile": look}, **QUIET})
    assert told(gw)["first_not_said"] == []


def test_a_gateway_from_before_it_says_nothing(tmp_path, monkeypatch):
    gw, _ = parcels(tmp_path, monkeypatch)
    old = rc.open_envelope(gw.chain.checkpoint(), {"parcels-gw/1": gw.chain.key.public_key()})
    assert old.model.work_not_shown is None and "work_not_shown" not in old.payload
