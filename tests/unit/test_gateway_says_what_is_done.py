"""What the gateway says at its start about the tools whose work it cannot tell apart from an answer: which
record is not read, and for which tools any good answer is a yes (docs/adr/0065). Each over HTTP and MCP."""

import pytest
from parcels import SHIPMENT, looks, parcels

ORDER = {"answer": {"field": "order.address", "done": ["{address}"]}}
FIELD_IT_LACKS = {"answer": {"field": "shipment.address", "done": ["{address}"]}}
LOOK_AT_ORDER = {**SHIPMENT, "tool": "lookup_order"}
FOUND_ONLY = {k: v for k, v in SHIPMENT.items() if k != "status"}
BY_CODE = {"tool": "lookup_shipment", "args": {"order_id": "order_id"}, "status_code": {"done": [200]}}
QUIET = {"remove_person": {"answer": {"field": "removed", "done": ["true"]}}}  # so that it is not in a line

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
