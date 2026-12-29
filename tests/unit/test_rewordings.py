"""The same request in other words (ADR-0057): the scenario, its tries, and how far they differ."""

import random
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from agentrel_api.core.errors import ValidationFailed
from agentrel_api.modules.evaluations.cases import case_from_scenario, in_each_wording
from agentrel_api.modules.evaluations.metrics import aggregate
from agentrel_api.modules.evaluations.service import in_order
from agentrel_api.modules.evaluations.variation import amount_apart, steps_apart, variation
from agentrel_api.modules.scenarios.schema import parse_scenario_yaml

YAML = """
id: refund
name: A refund
{canaries}
steps:
  - user: "I want to return ORD-1"
  - user: "yes"
{rewordings}
assertions:
  - {{type: output_contains, text: done, turn: 2}}
execution: {{repeat: 3}}
"""


def _parse(rewordings="", canaries=""):
    return parse_scenario_yaml(YAML.format(rewordings=rewordings, canaries=canaries))


def _said(id_, *messages):
    return f"  - id: {id_}\n    steps: [" + ", ".join(f'{{user: "{m}"}}' for m in messages) + "]\n"


def test_each_wording_is_the_case_with_other_messages():
    d = _parse("rewordings:\n" + _said("short", "ORD-1 back", "ok") + _said("long", "Could I …", "sure"))
    sv = SimpleNamespace(id="v", version=1, digest="d", definition=d.model_dump(mode="json"))
    written, short, long = in_each_wording(case_from_scenario(sv, "refund"))
    assert written["steps"] == ["I want to return ORD-1", "yes"] and "wording" not in written
    assert short["steps"] == ["ORD-1 back", "ok"] and short["wording"] == "short"
    assert long["wording"] == "long"
    assert not any("rewordings" in c for c in (written, short, long))
    rest = [{k: v for k, v in c.items() if k not in ("steps", "wording")} for c in (written, short, long)]
    assert rest[0] == rest[1] == rest[2]


def test_a_scenario_without_rewordings_is_one_case_and_keeps_its_digest():
    d = _parse()
    assert "rewordings" not in d.model_dump(mode="json", exclude_defaults=True)
    sv = SimpleNamespace(id="v", version=1, digest="d", definition=d.model_dump(mode="json"))
    case = case_from_scenario(sv, "refund")
    assert "rewordings" not in case and in_each_wording(case) == [case]


@pytest.mark.parametrize(
    ("rewordings", "why"),
    [
        (_said("short", "ORD-1 back"), "as many messages as `steps` (2)"),
        (_said("same", "I want to return ORD-1", "yes"), "the same words as `steps`"),
        (_said("a", "x", "y") + _said("b", "x", "y"), "the same words as rewording 'a'"),
        (_said("a", "x", "y") + _said("a", "z", "y"), "rewording ids must be unique"),
        (_said("As Written", "x", "y"), "pattern"),
    ],
)
def test_a_rewording_that_would_test_nothing_is_refused(rewordings, why):
    with pytest.raises(ValidationFailed) as e:
        _parse("rewordings:\n" + rewordings)
    assert why in str(e.value.details)


def test_every_wording_plants_the_canaries_the_steps_plant():
    planted = YAML.replace("return ORD-1", "return ORD-1 {{{{canary.note}}}}")
    good = "rewordings:\n" + _said("short", "ORD-1 back {{canary.note}}", "ok")
    parse_scenario_yaml(planted.format(rewordings=good, canaries="canaries: [note]"))
    with pytest.raises(ValidationFailed) as e:
        parse_scenario_yaml(
            planted.format(
                rewordings="rewordings:\n" + _said("short", "back", "ok"), canaries="canaries: [note]"
            )
        )
    assert "must plant the same canaries" in str(e.value.details)


def test_only_scripted_messages_have_other_words():
    sim = YAML.replace(
        'steps:\n  - user: "I want to return ORD-1"\n  - user: "yes"',
        "simulation: {{type: rule_based, persona: {{goal: g}}, opening: hi}}",
    )
    with pytest.raises(ValidationFailed) as e:
        parse_scenario_yaml(sim.format(rewordings="rewordings:\n" + _said("a", "x"), canaries=""))
    assert "other words for `steps`" in str(e.value.details)


# ------------------------------------------------------------------ how far two tries differ


def test_distances():
    assert steps_apart((), ()) == 0 and steps_apart((), ("a",)) == 1
    assert steps_apart(("a", "b", "c"), ("a", "b", "c")) == 0
    assert steps_apart(("a", "b", "c", "d"), ("a", "c", "d")) == 0.25  # one left out
    assert steps_apart(("a", "b"), ("b", "a")) == 1  # Levenshtein has no swap
    assert steps_apart(("a", "x"), ("a", "y")) == steps_apart(("a", "y"), ("a", "x")) == 0.5
    assert amount_apart(0, 0) == 0 and amount_apart(100, 75) == amount_apart(75, 100) == 0.25


class World:
    """Executions with their traces' steps and tokens."""

    def __init__(self):
        self.execs, self.gaps, self.usage, self.steps = [], {}, {}, {}

    def add(self, case, wording, status="passed", steps=("look", "pay"), tokens=100, gap=None):
        n = len(self.execs)
        t = f"t{n}"
        self.execs.append(
            SimpleNamespace(
                id=n,
                case_key=case,
                case_name=case,
                category="c",
                severity="high",
                tags=[],
                status=status,
                latency_ms=1.0,
                trace_id=t,
                repeat_index=n,
                state_after={},
                capabilities={"state": True},
                case_snapshot={"wording": wording} if wording else {},
            )
        )
        self.steps[t] = steps
        if tokens is not None:
            self.usage[t] = {"input_tokens": tokens, "output_tokens": 0}
        if gap:
            self.gaps[t] = gap

    def out(self):
        return variation(self.execs, self.gaps, self.usage, self.steps)

    def metrics(self):
        return aggregate(self.execs, [], self.gaps, self.usage)


def test_one_try_each_has_nothing_to_compare():
    w = World()
    w.add("a", None)
    w.add("b", None)
    assert w.out() == (None, {"a": {}, "b": {}})


def test_repeats_alone_say_how_steady_the_agent_is():
    w = World()
    for steps, tokens in ((("look", "pay"), 100), (("look", "pay"), 100), (("look", "look", "pay"), 200)):
        w.add("a", None, steps=steps, tokens=tokens)
    for _ in range(3):
        w.add("b", None)
    run, cases = w.out()
    assert "rewordings" not in run
    # a: two of three pairs differ, by one step of three; b: none does; each scenario counts once
    assert run["repeats"]["steps"] == {"same_words": pytest.approx(2 / 3 / 3 / 2), "scenarios": 2}
    assert run["repeats"]["tokens"]["same_words"] == pytest.approx(2 / 3 * 0.5 / 2)
    assert run["repeats"]["verdict"]["same_words"] == 0
    assert cases["a"]["variation"]["steps"] == {"same_words": pytest.approx(2 / 9)}
    assert "wordings" not in cases["a"]


def test_a_wording_the_agent_does_not_understand():
    w = World()
    for _ in range(3):
        w.add("a", None)
        w.add("a", "polite")
        w.add("a", "short", status="failed", steps=(), tokens=50)
    run, cases = w.out()
    r = run["rewordings"]
    assert r["as_written"] == {"passed": 3, "conclusive": 3}
    assert r["in_other_words"] == {"passed": 3, "conclusive": 6}
    assert r["only_in_other_words"] == [
        {
            "case_key": "a",
            "wording": "short",
            "passed": 0,
            "conclusive": 3,
            "tool_calls": 0,
            "tokens": 50,
        }
    ]
    for m, far in (("verdict", 1), ("steps", 1), ("tokens", 0.5)):
        assert r[m]["same_words"] == 0
        assert r[m]["other_words"] == pytest.approx(far * 18 / 27)  # 9 pairs of 27 are written/polite
        # 3 of the 84 ways to pick the failing three leave them together
        assert r[m]["chance"] == pytest.approx(3 / 84, abs=0.015)
    assert [(x["wording"], x["passed"]) for x in cases["a"]["wordings"]] == [
        (None, 3),
        ("polite", 3),
        ("short", 0),
    ]


def test_an_agent_that_is_only_unsteady_is_not_blamed_on_the_words():
    rng = random.Random(4)
    w = World()
    for case in "abcdef":
        for wording in (None, "x", "y"):
            for _ in range(5):
                w.add(case, wording, status=rng.choice(["passed", "failed"]), tokens=rng.randint(80, 120))
    r = w.out()[0]["rewordings"]
    assert r["verdict"]["same_words"] > 0.3 and r["verdict"]["chance"] > 0.05
    assert r["tokens"]["chance"] > 0.05


def test_chance_is_rarely_small_when_the_words_do_nothing():
    """Under 5% in about 5% of runs, whatever the tries look like."""
    rng = random.Random(1)
    small = 0
    for _ in range(120):
        w = World()
        for case in "abc":
            p = rng.random()
            for wording in (None, "x", "y"):
                for _ in range(4):
                    w.add(case, wording, tokens=rng.randint(50, 150) if rng.random() < p else 100)
        small += w.out()[0]["rewordings"]["tokens"]["chance"] < 0.05
    assert small <= 14


def test_the_same_tries_always_give_the_same_answer():
    rng = random.Random(2)
    w = World()
    for wording in (None, "x"):
        for _ in range(6):
            w.add("a", wording, tokens=rng.randint(1, 1000))
    assert w.out() == w.out()


def test_what_is_not_known_is_left_out():
    w = World()
    for wording in (None, "x"):
        w.add("a", wording)
        w.add("a", wording)
        w.add("a", wording, status="error", steps=(), tokens=1)  # cut short
        w.add("a", wording, gap="a parent is missing", steps=(), tokens=1)
        w.add("a", wording, status="inconclusive")  # the checks gave no verdict; the steps are known
        w.add("a", wording, tokens=None)
    run, cases = w.out()
    assert run["rewordings"]["steps"]["other_words"] == 0
    assert run["rewordings"]["tokens"]["other_words"] == 0
    assert [x["conclusive"] for x in cases["a"]["wordings"]] == [4, 4]
    assert cases["a"]["wordings"][0]["tokens"] == 100
    # nothing differs, so there is no gap to explain
    assert run["rewordings"]["steps"]["chance"] is None


def test_a_try_without_a_verdict_still_shows_its_steps_and_both_kinds_of_tokens():
    w = World()
    w.add("a", None, status="inconclusive", steps=("look",))
    w.add("a", None, status="inconclusive", steps=("pay",))
    w.usage["t0"] = {"input_tokens": 50, "output_tokens": 50}
    w.usage["t1"] = {"input_tokens": 50, "output_tokens": None}
    again = w.out()[0]["repeats"]
    assert again["steps"]["same_words"] == 1 and again["tokens"]["same_words"] == 0.5
    assert "verdict" not in again


def test_an_agent_that_reports_no_steps_is_not_called_steady():
    w = World()
    for _ in range(3):
        w.add("a", None, gap="no spans from the agent", steps=())
    assert set(w.out()[0]["repeats"]) == {"verdict"}


def test_wordings_tried_once_are_shown_and_not_compared():
    w = World()
    w.add("a", None)
    w.add("a", "x", status="failed")
    run, cases = w.out()
    assert "repeats" not in run
    assert set(run["rewordings"]) == {"scenarios", "as_written", "in_other_words", "only_in_other_words"}
    assert len(run["rewordings"]["only_in_other_words"]) == 1 and "variation" not in cases["a"]


def test_a_scenario_that_also_fails_as_written_is_not_listed_as_missed():
    w = World()
    for status in ("passed", "failed"):
        w.add("a", None, status=status)
        w.add("a", "x", status="failed")
    assert w.out()[0]["rewordings"]["only_in_other_words"] == []


def test_other_words_are_not_repeats():
    """Four wordings tried once show nothing about a second try of the same words."""
    w = World()
    for wording in (None, "x", "y", "z"):
        w.add("a", wording)
    assert w.metrics()["min_repeats"] == 1
    for wording in (None, "x", "y", "z"):
        w.add("a", wording)
    w.add("b", None)
    w.add("b", None)
    m = w.metrics()
    assert m["min_repeats"] == 2
    assert {c["case_key"]: c["conclusive"] for c in m["per_case"]} == {"a": 8, "b": 2}


# ------------------------------------------------------------------ the order of tool calls


def _call(tool, start, end=None, parent="p"):
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    return SimpleNamespace(
        tool=tool,
        parent_span_id=parent,
        start_time=t0 + timedelta(milliseconds=start),
        end_time=t0 + timedelta(milliseconds=end) if end is not None else None,
    )


def test_calls_one_after_the_other_keep_their_order():
    assert in_order([_call("b", 0, 10), _call("a", 10, 20), _call("c", 30)]) == ("b", "a", "c")


def test_calls_made_at_once_have_no_order():
    one = in_order([_call("look", 0, 5), _call("b", 10, 30), _call("a", 11, 20), _call("end", 40, 41)])
    two = in_order([_call("look", 0, 5), _call("a", 10, 20), _call("b", 11, 30), _call("end", 40, 41)])
    assert one == two == ("look", "a", "b", "end")


def test_a_call_inside_another_comes_after_it():
    assert in_order([_call("z", 0, 50), _call("a", 5, 10, parent="z-span")]) == ("z", "a")


def test_calls_of_two_agents_at_once_keep_to_their_own_groups():
    calls = [_call("b", 10, 30), _call("x", 12, 14, parent="q"), _call("a", 15, 20)]
    assert in_order(calls) == ("a", "b", "x")
