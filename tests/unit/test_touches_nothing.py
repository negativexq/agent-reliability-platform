"""`touches: {}` is believed (docs/adr/0073), so it is said who says it, and why. Nothing here protects a
record: the calls go through, and a person can see that nobody asks."""

from pathlib import Path
from typing import Any

import cs_demo
import pytest
import yaml
from agentrel_guardrails.policy import GuardrailPolicy, load_policy, policy_digest

from tests.unit import bookings
from tests.unit.bookings import ACTS, READS, building, policy
from tests.unit.test_objects import go, last_checkpoint, takes

WHY = "pins a note to the board in the hall"
SAYS = "the policy says `touches: {}`"


def named(**tools: Any) -> dict[str, str | None]:
    return load_policy(policy({"post_note": None, **tools})).touch_nothing()


def none(**more: Any) -> dict[str, Any]:
    return {"touches": {}, **more}


# -------------------------------------------------------------- which tools, and what is a reason


@pytest.mark.parametrize(
    ("tool", "is_named"),
    [
        (none(labels=["changes_state"]), True),
        (none(labels=["external_comms"]), True),
        (none(labels=["reads_private"]), True),
        (none(labels=["untrusted_input", "reads_private"]), True),
        (none(critical=True, labels=[]), True),
        (none(), True),  # nobody has said that it does none of this, and leaving the label off is no way out
        (none(labels=[]), False),
        (none(labels=["untrusted_input"]), False),
        # another rule is no answer to whose record it is
        (none(labels=["changes_state"], rate_limit={"max": 1}), True),
        (none(labels=["changes_state"], approval={"action": "a", "bind": ["text"]}), True),
        ({"labels": ["changes_state"], "touches": {"booking": "booking_id"}}, False),
    ],
)
def test_who_is_named(tool, is_named):
    assert named(new=tool) == ({"new": None} if is_named else {})
    if is_named:
        assert named(new={**tool, "touches_nothing": WHY}) == {"new": WHY}


def test_a_reason_is_kept_also_where_none_is_asked_for():
    assert named(new=none(labels=[], touches_nothing=WHY)) == {"new": WHY}


@pytest.mark.parametrize(
    ("tool", "said"),
    [
        ({"touches": {"booking": "booking_id"}, "touches_nothing": WHY}, "here it is not"),
        ({"touches_nothing": WHY}, "here it is not"),
        (none(touches_nothing=""), "should match pattern"),
        (none(touches_nothing=" \n "), "should match pattern"),
        (
            none(touches_nothing="a\x00b"),
            "should match pattern",
        ),  # no text for a database
        (none(touches_nothing="x" * 201), "at most 200"),
        (none(touches_nothing=True), "valid string"),
        (none(touches_nothing=["a"]), "valid string"),
    ],
)
def test_what_is_no_reason_does_not_load(tool, said):
    with pytest.raises(ValueError, match=said):
        load_policy(policy({"new": {**ACTS, **tool}}))


def test_a_reason_over_several_lines_is_one():
    text = "touches: {}\ntouches_nothing: |\n  pins a note\n  to the board\n"
    assert named(new={**ACTS, **yaml.safe_load(text)}) == {"new": "pins a note to the board"}


# ---------------------------------------------------------------------------- what stays as it was


def test_a_policy_without_reasons_is_the_policy_it_was():
    """The digest is the one from before the field, as a number and not as compared with itself."""
    old = load_policy(policy())
    assert policy_digest(old) == "sha256:1bef76995106e0164707ef620098b1f7b23085f522d08a03fc9ac87cb7ae4dfc"
    assert "touches_nothing" not in old.model_dump_json(exclude_none=True)
    more = load_policy(policy({"post_note": {**ACTS, "touches": {}, "touches_nothing": WHY}}))
    assert policy_digest(more) != policy_digest(old)  # what a person has said is part of what was approved


def test_a_reason_changes_no_decision(tmp_path, monkeypatch):
    calls = [("post_note", {"text": "a"}), ("post_note", {"text": "a", "booking_id": "B-can"})]
    said = []
    for i, more in enumerate(({}, {"touches_nothing": WHY})):
        rules = policy({"post_note": {**ACTS, "touches": {}, **more}})
        gw, _ = building(tmp_path / str(i), monkeypatch, facts=bookings.FACTS, rules=rules)
        said.append(go(gw, *calls, ("cancel", {"booking_id": "B-can"}), ("cancel", {"booking_id": "B-1"})))
    assert said[0] == said[1] == [200, 403, 403, 200]


def test_the_policy_can_be_written_without_objects():
    """For what reads the rules at the tools, such as an agent contract."""
    given = {k: v for k, v in policy()["tools"].items() if k in ("whoami", "cancel", "post_note")}
    given["post_note"] = {**given["post_note"], "touches_nothing": WHY}
    flat = load_policy({"id": "b", "tools": given, "objects": bookings.OBJECTS}).without_objects()
    again = GuardrailPolicy.model_validate(flat.model_dump(by_alias=True, exclude_none=True))
    assert policy_digest(again) == policy_digest(flat)


# ---------------------------------------------------------------------------- the gateway says it


def shown(gw) -> Any:
    given = last_checkpoint(gw).nobody_asks.model_dump()["touches_nothing"]
    return given and {x["tool"]: x["why"] for x in given}


both = pytest.mark.parametrize("over", ["http", "mcp"])


@both
def test_what_takes_a_record_by_another_name_or_makes_one_for_somebody_else_is_named(
    tmp_path, monkeypatch, caplog, over
):
    """Both say `touches: {}`. The one takes the booking as `ref`. The other touches no booking, truthfully,
    and makes one for the person it is told. Both have a rate limit, so no other list had them."""
    limited = {**ACTS, "touches": {}, "rate_limit": {"max": 5}}
    tools = {
        "cancel_by": {**limited, "arguments": takes("ref")},
        "book": {**limited, "arguments": takes("person", "room")},
        "post_note": {**ACTS, "touches": {}, "touches_nothing": WHY},
    }
    gw, there = building(tmp_path, monkeypatch, over, facts=bookings.FACTS, rules=policy(tools))
    assert shown(gw) == {"book": None, "cancel_by": None, "post_note": WHY}
    asks = last_checkpoint(gw).nobody_asks
    assert not {"book", "cancel_by"} & {*gw.no_rule()["tools"], *asks.not_known}
    assert (asks.lacking, asks.told_by_less) == ([], None)
    (line,) = [m for r in caplog.records if SAYS in (m := r.getMessage())]
    assert line.startswith(f"book, cancel_by: {SAYS}")
    if over == "http":  # it is a warning, and it stops nothing
        assert go(gw, ("cancel_by", {"ref": "B-can"}), ("book", {"person": "can", "room": "4"})) == [200] * 2
        assert [t for t, _ in there.done] == ["cancel_by", "book"]


def test_with_every_reason_the_log_is_quiet_and_with_no_such_tool_the_field_is_left_out(
    tmp_path, monkeypatch, caplog
):
    rules = policy({"post_note": {**ACTS, "touches": {}, "touches_nothing": WHY}})
    gw, _ = building(tmp_path / "1", monkeypatch, facts=bookings.FACTS, rules=rules)
    assert shown(gw) == {"post_note": WHY} and SAYS not in caplog.text
    gw, _ = building(tmp_path / "2", monkeypatch, facts=bookings.FACTS, rules=policy({"post_note": None}))
    assert "touches_nothing" not in gw.nobody_asks()  # a platform from before it refuses the field


def test_a_policy_without_objects_says_nothing_of_it(tmp_path, monkeypatch, caplog):
    tools = {"whoami": {"labels": []}, "post_note": ACTS, "door_code": READS}
    gw, _ = building(tmp_path, monkeypatch, rules={"id": "b", "tools": tools})
    assert shown(gw) is None and SAYS not in caplog.text


def test_a_tool_that_nobody_can_call_is_not_named(tmp_path, monkeypatch):
    """It is in the policy and has no route."""
    gw, _ = building(tmp_path, monkeypatch, facts=bookings.FACTS)
    assert shown(gw) == {"post_note": None}
    gw.config.tools.pop("post_note")
    assert "post_note" in gw.engine.policy.touch_nothing() and gw.touch_nothing() == []


def test_the_demo_says_why_of_each():
    demo = load_policy((Path(cs_demo.__file__).parent / "guardrails.yaml").read_text())
    assert set(demo.touch_nothing()) == {"find_refund", "escalate_to_human", "send_email"}
    assert all(demo.touch_nothing().values())
