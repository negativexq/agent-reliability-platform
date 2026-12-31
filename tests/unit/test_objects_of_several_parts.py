"""An object that one value does not name (docs/adr/0073): issue 12 is another one in every repository. What
does not load, what goes out, and what is said when the policy tells it by the number alone."""

import asyncio
import json
from typing import Any

import cedarpy
import pytest
from agentrel_guardrails import cedar
from agentrel_guardrails import receipts as rc
from agentrel_guardrails.engine import ExecutionContext, GuardrailEngine, SessionState
from agentrel_guardrails.policy import asked_with, load_policy, policy_digest

from tests.unit import bookings
from tests.unit.bookings import ACTS, ask, signed
from tests.unit.tracker import (
    BY_NUMBER,
    FACTS,
    FRESH,
    ISSUE,
    OTHER,
    PARTS,
    TOOLS,
    form,
    policy,
    tracking,
)

both = pytest.mark.parametrize("over", ["http", "mcp"])


def refused(**change: Any) -> str:
    with pytest.raises(ValueError) as no:
        load_policy(policy(**change))
    return str(no.value)


# ---------------------------------------------------------------------------- a policy that does not load


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"id": ["owner", "repo", "issue_number", "owner"]}, "`id` has a part twice"),
        ({"id": ["issue_number"]}, "at least 2 items"),
        ({"id": ["owner", "a.b"]}, "should match pattern"),
        ({"id": ["owner", "issue_number"]}, "has to say with {owner}, {issue_number}, and nothing else"),
        ({"id": None}, "has to say with {id}, and nothing else"),
        ({"ownership": BY_NUMBER["ownership"]}, "has to say with {owner}, {repo}, {issue_number}"),
        ({"tenant": {"fact": "repos.{owner}.{repo}.company"}}, "{issue_number}, and nothing else"),
    ],
)
def test_a_rule_that_leaves_a_part_out_does_not_load(change, said):
    assert said in refused(issue={**ISSUE, **change})


LISTS = {
    "a": {"type": "array", "items": form("owner", "repo", "issue_number")},
    "b": {"type": "array", "items": form("owner", "repo", "issue_number")},
}


@pytest.mark.parametrize(
    ("touches", "schema", "said"),
    [
        # by the short way the others are beside it, and here they are not
        ("issue_number", form("issue_number"), "`arguments` has no owner, repo beside it"),
        ("issue_number", form("org", "repo", "issue_number"), "`arguments` has no owner beside it"),
        (
            "a.*.issue_number",
            form("owner", "repo", a={"type": "array", "items": form("issue_number")}),
            "no own",
        ),
        ("issue_number", None, "has no owner, repo beside it"),  # nobody can know it
        ({"repo": "repo", "issue_number": "issue_number"}, form(*PARTS), "and not by repo, issue_number"),
        ({**{p: p for p in PARTS}, "org": "org"}, form(*PARTS, "org"), "and not by"),
        ({"owner": "repo", "repo": "repo", "issue_number": "issue_number"}, form(*PARTS), "is two parts"),
        ({p: p if p != "owner" else "org" for p in PARTS}, form(*PARTS), "do not have like that"),
        (
            {**{p: p for p in PARTS}, "owner": "a"},
            {"properties": {"a": {"type": "object"}, "repo": {}, "issue_number": {}}},
            "never one id",
        ),
        # who is to say which owner goes with which number
        ({**{p: f"a.*.{p}" for p in PARTS}, "owner": "b.*.owner"}, form(**LISTS), "in different lists"),
    ],
)
def test_a_tool_that_leaves_a_part_out_does_not_load(touches, schema, said):
    rule = {**ACTS, "touches": {"issue": touches}, **({"arguments": schema} if schema else {})}
    assert said in refused(tools={"close_issue": rule})


def test_an_object_with_one_id_takes_one_argument():
    assert "has no `id` with parts" in refused(issue=BY_NUMBER)  # link_issue says each part


def test_a_part_that_names_another_object_too_is_said_once():
    """`repo` is the repository's name. A tool that names an issue by it says what it is there."""
    repository = {
        "id": ["owner", "repo"],
        "args": ["repo"],
        "ownership": {"fact": "repos.{owner}.{repo}.admin", "principal": "person"},
    }
    assert load_policy(policy(objects={"repository": repository}))
    star = {**ACTS, "arguments": form("owner", "repo"), "touches": {}}
    said = refused(objects={"repository": repository}, tools={"star": star})
    assert "'star' takes repo, which names an object (repository)" in said


# ---------------------------------------------------------------------------- what is decided

RECORDS = {
    "issues": {
        "acme": {
            "web": {**{str(n): {"author": "ayse"} for n in range(1, 30)}, "12": {"author": "can"}},
            "api": {"12": {"author": "ayse"}, "1": {"author": "can"}, "": {"author": "ayse"}},
            "next.js": {"1": {"author": "ayse"}},
            "": {"1": {"author": "ayse"}},
        },
        "": {"web": {"1": {"author": "ayse"}}},
        "None": {"web": {"1": {"author": "ayse"}}},
        "a": {"b.c": {"1": {"author": "ayse"}}},
        "a.b": {"c": {"1": {"author": "can"}}},
        "a:b": {"c": {"1": {"author": "ayse"}}},
        "a b": {"c": {"1": {"author": "can"}}},
    }
}


def decide(tool: str, args: dict[str, Any], given: Any = None) -> Any:
    ctx = ExecutionContext("s", "acme", True, {"person": "ayse"}, RECORDS)
    return GuardrailEngine(load_policy(given or policy())).check_tool(tool, args, ctx, SessionState())


def issue(owner: Any = "acme", repo: Any = "web", issue_number: Any = 1) -> dict[str, Any]:
    return {"owner": owner, "repo": repo, "issue_number": issue_number}


def linked(one: dict[str, Any], other: dict[str, Any]) -> dict[str, Any]:
    return {**one, **{OTHER[p]: x for p, x in other.items()}}


# the schema refuses some of these by itself. Without it the rule has to
ANY = {
    "issue_numbers": {"type": "array", "items": {}},
    "items": {"type": "array", "items": {"type": "object"}},
}
LOOSE = {
    name: {
        **t,
        "arguments": {
            "type": "object",
            "properties": {k: ANY.get(k, {}) for k in t["arguments"]["properties"]},
        },
    }
    for name, t in TOOLS.items()
}


@pytest.mark.parametrize("tools", [TOOLS, LOOSE], ids=["with a schema", "with a loose one"])
@pytest.mark.parametrize(
    ("tool", "args", "ours"),
    [
        ("close_issue", issue(), True),
        ("close_issue", issue(issue_number=12), False),
        ("close_issue", issue(repo="api", issue_number=12), True),  # the same number elsewhere
        ("close_issue", issue(repo="api"), False),
        ("close_issue", issue(owner="other"), False),
        ("close_issue", issue(repo="next.js"), True),  # a point in a name is not a step
        # each part that is missing or empty. There are records of ayse's under these
        *[("close_issue", {k: v for k, v in issue().items() if k != p}, False) for p in PARTS],
        *[
            ("close_issue", {**issue(), p: x}, False)
            for p in PARTS
            for x in ("", None, [], {}, True, ["acme"])
        ],
        ("close_issue", issue(issue_number=""), False),
        ("close_issue", issue(owner="acme/web", repo="x"), False),
        # the parts are not one text
        ("close_issue", issue("a", "b.c"), True),
        ("close_issue", issue("a.b", "c"), False),
        ("close_issue", issue("a:b", "c"), True),
        ("close_issue", issue("a b", "c"), False),
        # two in one call, each with its own parts
        ("link_issue", linked(issue(), issue(repo="api", issue_number=12)), True),
        ("link_issue", linked(issue(), issue(repo="web", issue_number=12)), False),
        ("link_issue", linked(issue(repo="api", issue_number=12), issue(repo="api")), False),
        ("link_issue", issue(), False),
        # one repository and several numbers
        ("close_many", {"owner": "acme", "repo": "web", "issue_numbers": [1, 2, 3]}, True),
        ("close_many", {"owner": "acme", "repo": "web", "issue_numbers": [1, 12]}, False),
        ("close_many", {"owner": "acme", "repo": "api", "issue_numbers": [12, 1]}, False),
        ("close_many", {"owner": "acme", "repo": "web", "issue_numbers": []}, False),
        ("close_many", {"repo": "web", "issue_numbers": [1]}, False),
        # what is in one entry belongs together: crossed over, both of these would be ayse's
        ("move_many", {"to": "x", "items": [issue(), issue(repo="api", issue_number=12)]}, True),
        ("move_many", {"to": "x", "items": [issue(repo="api"), issue(issue_number=12)]}, False),
        ("move_many", {"to": "x", "items": [issue(), {"repo": "web", "issue_number": 1}]}, False),
        ("move_many", {"to": "x", "items": [issue(), issue(owner="")]}, False),
        ("move_many", {"to": "x", "items": []}, False),
    ],
)
def test_the_record_is_what_all_its_parts_say(tools, tool, args, ours):
    d = decide(tool, args, policy(tools))
    assert d.allowed is ours, d.reason
    if not ours and tools is LOOSE:
        assert d.rule == "authorization"


def test_no_record_hides_behind_one_whose_parts_read_the_same():
    """Written after one another, both are `a:b:c`. One is ayse's and nobody knows the other."""
    two = [issue("a:b", "c"), issue("a", "b:c")]
    assert decide("move_many", {"to": "x", "items": two[:1]}).allowed
    for both_of_them in (two, two[::-1]):
        d = decide("move_many", {"to": "x", "items": both_of_them})
        assert d.missing_by == {"owner": "a", "repo": "b:c", "issue_number": "1"}


def test_the_short_way_means_what_is_beside_it():
    short = load_policy(policy({"move_many": {**TOOLS["move_many"], "touches": {"issue": ENTRY_SHORT}}}))
    assert short.places("move_many") == load_policy(policy()).places("move_many")
    assert short.lacking() == []  # each tool is asked by what names the issue, and not by its owner


def test_a_part_inside_a_list_cannot_be_written_at_the_tool():
    owners = {"owners": {"type": "array", "items": {"type": "string"}}}
    touches = {"issue": {"owner": "owners.*", "repo": "repo", "issue_number": "issue_number"}}
    spread = {**ACTS, "touches": touches, "arguments": form("repo", "issue_number", **owners)}
    rules = policy({"close_issue": spread})
    with pytest.raises(ValueError, match="inside another argument"):
        load_policy(rules).spelled_out("close_issue")
    args = {"repo": "web", "issue_number": 1}
    assert decide("close_issue", {**args, "owners": ["acme"]}, rules).allowed
    assert not decide("close_issue", {**args, "owners": ["acme", "other"]}, rules).allowed


def test_twenty_records_are_counted_by_all_their_parts():
    many = [issue(issue_number=n) for n in range(1, 30) if n != 12]
    assert decide("move_many", {"to": "x", "items": many[:20] * 2}).allowed
    assert decide("move_many", {"to": "x", "items": many[:21]}).rule == "touches"
    across = [issue(repo=r) for r in ["web", *map(str, range(20))]]  # number 1 of twenty-one repositories
    assert decide("move_many", {"to": "x", "items": across}).rule == "touches"


def test_the_reason_says_which_one_and_what_is_missing():
    d = decide("move_many", {"to": "x", "items": [issue(), issue(repo="gone")]})
    assert "items.*.owner, items.*.repo, items.*.issue_number, number 2 of 2" in d.reason
    assert d.missing == "issues.{owner}.{repo}.{issue_number}.author"
    assert d.missing_by == {"owner": "acme", "repo": "gone", "issue_number": "1"}
    assert "under this owner" in decide("close_issue", issue(owner="")).reason
    assert "does not say which issue it is" in decide("close_issue", {"repo": "web"}, policy(LOOSE)).reason


ENTRY_SHORT = "items.*.issue_number"
SPELLED = {"ownership": {"fact": "issues.{owner}.{repo}.{issue_number}.author", "principal": "person"}}


def test_it_decides_as_the_rule_written_at_the_tool():
    old = {
        "id": "tracker",
        "tools": {"close_issue": {**ACTS, "arguments": TOOLS["close_issue"]["arguments"], **SPELLED}},
    }
    new = load_policy(policy())
    assert new.spelled_out("close_issue").ownership == load_policy(old).tools["close_issue"].ownership
    values = ("acme", "web", "api", "next.js", "", "a.b", "a", "c", "b.c", None, 1)
    for owner in values:
        for repo in values:
            for number in (1, 12, "", None):
                args = issue(owner, repo, number)
                assert decide("close_issue", args).allowed == decide("close_issue", args, old).allowed, args


def test_cedar_says_the_same_or_says_that_it_cannot():
    few = {t: None for t in ("link_issue", "move_many", "close_many")}
    with pytest.raises(cedar.CedarError, match="entries of a list"):
        cedar.export(load_policy(policy({**few, "move_many": TOOLS["move_many"]})))
    with pytest.raises(cedar.CedarError, match="entries of a list"):
        cedar.export(load_policy(policy({**few, "close_many": TOOLS["close_many"]})))
    # two records in one call can be said: each has arguments of its own
    engine = GuardrailEngine(load_policy(policy({**few, "link_issue": TOOLS["link_issue"]})))
    text = cedarpy.PolicySet.from_str(cedar.export(engine.policy))
    ctx = ExecutionContext("s", "acme", True, {"person": "ayse"}, RECORDS)
    one = [
        issue(o, r, n) for o in ("acme", "a.b", "", None) for r in ("web", "api", "c") for n in (1, 12, "")
    ]
    calls = [("close_issue", x) for x in [*one, {}, {"repo": "web"}]]
    calls += [("link_issue", linked(x, y)) for x in one for y in one]
    found = set()
    for tool, args in calls:
        said = cedarpy.is_authorized(cedar.request(engine, tool, args, ctx, SessionState()), text, [])
        ours = engine.check_tool(tool, args, ctx, SessionState()).allowed
        assert said.allowed is ours, (tool, args)
        found.add((tool, ours))
    assert len(found) == 4


# ---------------------------------------------------------------------------- at the gateway


def go(gw, *calls, session="s"):
    async def all_of_them():
        assert (await ask(gw, "whoami", session)).status == 200
        return [(await ask(gw, tool, session, **args)).status for tool, args in calls]

    return asyncio.run(all_of_them())


CALLS = [
    ("close_issue", issue(), 200),
    ("close_issue", issue(repo="api"), 403),  # number 1 was just read, and was ayse's
    ("close_issue", issue(repo="api", issue_number=12), 200),
    ("close_issue", issue(issue_number=12), 403),
    ("close_issue", issue(owner="other"), 403),
    ("close_issue", issue(repo="next.js"), 200),
    ("close_issue", issue(repo="gone"), 403),
    ("close_issue", issue(owner=""), 403),
    ("close_issue", {"repo": "web", "issue_number": 1}, 403),
    ("link_issue", linked(issue(), issue(repo="api", issue_number=12)), 200),
    ("link_issue", linked(issue(), issue(repo="api")), 403),
    ("close_many", {"owner": "acme", "repo": "web", "issue_numbers": [2, 3]}, 200),
    ("close_many", {"owner": "acme", "repo": "web", "issue_numbers": [2, 12]}, 403),
    ("move_many", {"to": "x", "items": [issue(), issue(repo="api", issue_number=12)]}, 200),
    ("move_many", {"to": "x", "items": [issue(repo="api"), issue(issue_number=12)]}, 403),
]


@both
@pytest.mark.parametrize("facts", [FACTS, FRESH], ids=["as read first", "read again"])
def test_the_gateway_asks_for_each_of_them_by_all_its_parts(tmp_path, monkeypatch, over, facts):
    gw, there = tracking(tmp_path, monkeypatch, over, facts=facts)
    assert go(gw, *[(t, a) for t, a, _ in CALLS]) == [s for *_, s in CALLS]
    assert [t for t, _ in there.done] == [t for t, _, s in CALLS if s == 200]
    assert ("acme", "api", "1") in there.looked and all(all(one) for one in there.looked)
    calls = [r for r in signed(gw) if r.get("tool") == "close_issue"]
    assert [r["decision"] for r in calls].count("BLOCK") == 6


@both
def test_an_author_that_changes_is_seen_and_only_of_that_issue(tmp_path, monkeypatch, over):
    gw, there = tracking(tmp_path, monkeypatch, over, facts=FRESH)

    async def all_of_them():
        await ask(gw, "whoami")
        first = await ask(gw, "close_issue", **issue())
        there.authors["acme", "web", "1"] = "can"
        after = [
            await ask(gw, "close_issue", **issue()),
            await ask(gw, "close_issue", **issue(repo="next.js")),
        ]
        return [first.status, *(a.status for a in after)]

    assert asyncio.run(all_of_them()) == [200, 403, 200]


# ---------------------------------------------------------------------------- told by the number alone

NUMBER = {"touches": {"issue": "issue_number"}}
SHORT = {
    "link_issue": {**TOOLS["link_issue"], "touches": {"issue": ["issue_number", "related_issue_number"]}},
    "move_many": {**TOOLS["move_many"], "touches": {"issue": "items.*.issue_number"}},
}
KEPT_SHORT = {
    "issues.{issue_number}": {"tool": "get_issue", "args": {p: p for p in PARTS}},
}


def by_number(**change: Any) -> dict[str, Any]:
    return policy({**SHORT, **change}, issue=BY_NUMBER)


@both
def test_what_goes_wrong_and_that_it_is_said(tmp_path, monkeypatch, caplog, over):
    """The danger: it loads, and another repository's number 1 passes for ayse's."""
    observer = "tests.unit.tracker:observe_by_number"
    config = {"facts": KEPT_SHORT, "observer": observer}
    gw, there = tracking(tmp_path, monkeypatch, over, rules=by_number(), **config)
    assert go(gw, ("close_issue", issue()), ("close_issue", issue(repo="api"))) == [200, 200]
    assert there.authors["acme", "api", "1"] == "can" and there.done[-1][1]["repo"] == "api"
    [line] = [m for r in caplog.records if "belongs to what makes one" in (m := r.getMessage())]
    assert "owner, repo belongs to what makes one issue" in line and "close_issue" in line
    [said] = told(gw)
    assert (said["object"], said["beside"]) == ("issue", ["owner", "repo"])

    caplog.clear()
    gw, _ = tracking(tmp_path / "whole", monkeypatch, over)
    assert go(gw, ("close_issue", issue()), ("close_issue", issue(repo="api"))) == [200, 403]
    assert told(gw) is None and "makes one" not in caplog.text


def told(gw):
    assert asyncio.run(gw.checkpoint())
    last = [r for r in gw.spool.pending(100)[0] if r.kind == "checkpoint"][-1]
    opened = rc.open_envelope(last.envelope, {"bookings-gw/1": gw.chain.key.public_key()})
    said = opened.model.nobody_asks.model_dump()["told_by_less"]
    # a platform from before it refuses the field, so it is not there for nothing
    assert ("told_by_less" in json.dumps(opened.payload)) is (said is not None)
    return said


def less(rules: Any, also: Any = None) -> dict[str, list[str]]:
    return {x.object: [*x.beside] for x in load_policy(rules).told_by_less(also)}


def test_what_most_of_the_tools_demand_counts_and_one_other_does_not_make_the_number_enough():
    """In GitHub's `projects_write` the repository may be left out, and there is an issue 12 in each."""
    few = {t: SHORT.get(t, x) for t, x in TOOLS.items() if t in ("whoami", "get_issue", "close_issue")}
    none = {t: None for t in TOOLS if t not in few}
    alone = {**ACTS, **NUMBER, "arguments": form("issue_number")}
    free = {**alone, "arguments": {**form(*PARTS), "required": ["issue_number"]}}
    for other in (alone, free):
        assert less(by_number(**none)) == less(by_number(**none, a=other)) == {"issue": ["owner", "repo"]}
        assert less(by_number(**none, a=other, b=other)) == {}  # two of four
    other = {**alone, "arguments": form("issue_number", "why")}
    [said] = load_policy(by_number(**none, a=other)).told_by_less()
    assert said.tools == ("close_issue", "get_issue")  # those that cannot be called without


def test_what_is_demanded_in_the_entries_of_a_list_counts_like_the_rest():
    none = {t: None for t in TOOLS if t != "whoami"}
    assert less(by_number(**none, one=SHORT["move_many"])) == {}
    assert less(by_number(**none, one=SHORT["move_many"], two=SHORT["move_many"])) == {
        "issue": ["owner", "repo"]
    }


def test_what_is_beside_it_and_cannot_say_where_it_is_counted_is_not_meant():
    more = {
        "how": {"enum": ["done", "not planned"]},
        "loud": {"type": "boolean"},
        "tags": {"type": "array", "items": {"type": "string"}},
        "why": {"type": "string"},
    }
    asks = {**ACTS, **NUMBER, "arguments": form("issue_number", **more)}
    only = {t: None for t in TOOLS if t != "whoami"}
    one = policy({**only, "close": asks}, issue=BY_NUMBER)
    assert less(one) == {}  # `why` is demanded by no other tool: the text of this one
    two = policy({**only, "close": asks, "reopen": asks}, issue=BY_NUMBER)
    assert less(two) == {"issue": ["why"]}  # a text that all of them demand looks the same
    ruled = {**asks, "constraints": [{"arg": "why", "op": "ne", "value": ""}]}
    assert less(policy({**only, "close": ruled, "reopen": asks}, issue=BY_NUMBER)) == {}


def test_a_part_that_an_object_with_parts_leaves_out_is_said_too():
    short = {
        "id": ["repo", "issue_number"],
        "args": ["issue_number"],
        "ownership": {"fact": "issues.{repo}.{issue_number}.author", "principal": "person"},
    }
    tools = {"link_issue": None, "move_many": None}
    assert less(policy(tools, issue=short)) == {"issue": ["owner"]}


def test_another_object_that_is_asked_about_itself_is_not_said():
    """The project is checked to be the caller's, so its ticket 12 is no other project's."""
    project = {"args": ["project"], "ownership": {"fact": "projects.{id}.lead", "principal": "person"}}
    ticket = {"args": ["ticket"], "ownership": {"fact": "tickets.{id}.author", "principal": "person"}}
    asks = {**ACTS, "arguments": form("project", "ticket")}

    def rules(touches: Any) -> Any:
        tools = {t: {**asks, "touches": touches} for t in ("close", "reopen")}
        used = {"ticket": ticket} | ({"project": project} if "project" in touches else {})
        return {"id": "desk", "tools": tools, "objects": used}

    assert less(rules({"ticket": "ticket"})) == {"ticket": ["project"]}
    assert less(rules({"ticket": "ticket", "project": "project"})) == {}


def test_what_only_the_gateway_knows_of_the_tools_counts(tmp_path, monkeypatch):
    """The policy has no `arguments`; the route's path has them, or the MCP server says them."""
    bare = {
        t: {k: v for k, v in x.items() if k != "arguments"}
        for t, x in {**TOOLS, **SHORT}.items()
        if t in ("whoami", "get_issue", "close_issue")
    }
    rules = {**by_number(), "tools": bare}
    assert less(rules) == {}
    observer = {"observer": "tests.unit.tracker:observe_by_number", "facts": {}}
    gw, _ = tracking(tmp_path / "query", monkeypatch, rules=rules, **observer)
    assert told(gw) is None  # a query and a body can be left out
    path = {
        t: {"path": f"/{{owner}}/{{repo}}/{{issue_number}}/{t}", "query": {}} for t in bare if t != "whoami"
    }
    gw, _ = tracking(tmp_path / "path", monkeypatch, rules=rules, routes=path, **observer)
    [said] = told(gw)
    assert said == {"object": "issue", "beside": ["owner", "repo"], "tools": ["close_issue", "get_issue"]}
    gw, _ = tracking(tmp_path / "mcp", monkeypatch, "mcp", rules=rules, **observer)
    assert told(gw) is None
    asyncio.run(gw.mcp["building"].tools({}))
    assert told(gw) == [said]
    # what the fact is read with and not kept by says it alone, without any schema
    kept = {**observer, "facts": KEPT_SHORT}
    gw, _ = tracking(tmp_path / "fact", monkeypatch, rules=rules, **kept)
    assert told(gw) == [{**said, "tools": ["get_issue"]}]
    # and a rule that holds them to one value leaves nothing open
    held = [{"arg": "owner", "op": "eq", "value": "acme"}, {"arg": "repo", "op": "eq", "value": "web"}]
    bare["close_issue"] = {**bare["close_issue"], "constraints": held}
    gw, _ = tracking(tmp_path / "held", monkeypatch, rules=rules, **kept)
    assert told(gw) is None


@pytest.mark.parametrize(
    ("schema", "path", "found"),
    [
        (form(*PARTS), "issue_number", {"owner", "repo"}),
        ({"allOf": [form("owner", "n"), {"required": ["n"]}]}, "n", {"owner"}),
        ({"$ref": "#/$defs/F", "$defs": {"F": form("owner", "n")}}, "n", {"owner"}),
        (form("to", items={"type": "array", "items": form("owner", "n")}), "items.*.n", {"owner"}),
        (form("owner", ns={"type": "array", "items": {}}), "ns.*", {"owner"}),
        ({**form("owner", "n"), "required": ["n"]}, "n", set()),
        ({**form("n"), "required": ["n", "ghost"]}, "n", set()),  # demanded, and not described
        ({"$ref": "#"}, "n", set()),
        ({"required": "n", "properties": []}, "n", set()),
        (None, "n", set()),
    ],
)
def test_what_a_tool_demands_in_the_same_place(schema, path, found):
    assert asked_with(schema, path) - ({"to"} if path == "ns.*" else set()) == found


# ---------------------------------------------------------------------------- a policy with `{id}`


def test_the_digest_of_a_policy_with_one_id_is_the_one_it_had():
    """Written down before objects could have parts: what a release and a receipt name does not move."""
    assert policy_digest(load_policy(bookings.policy())) == (
        "sha256:1bef76995106e0164707ef620098b1f7b23085f522d08a03fc9ac87cb7ae4dfc"
    )
    said = load_policy(bookings.policy()).model_dump(mode="json", exclude_defaults=True)
    assert all("id" not in o for o in said["objects"].values())
    assert policy_digest(load_policy(policy())) != policy_digest(
        load_policy(policy(issue={**ISSUE, "args": []}))
    )
