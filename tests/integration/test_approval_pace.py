"""Whether what people approve can have been read (ADR-0060): an office agent asks before it mails somebody
outside, deletes files or exports contacts, and two people decide. The clock is the test's."""

import threading
import time
from datetime import timedelta

import pytest
from agentrel_api.core.db import get_engine, utcnow
from agentrel_api.modules.approvals import pace, router
from agentrel_cli.client import ApiError
from sqlalchemy import text

from tests.conftest import ADMIN, REVIEWER, api_for
from tests.support.waits import WAIT_S

pytestmark = pytest.mark.integration

BODY = (
    "Dear {who}, thank you for asking about the {what}. The offer is attached and holds until the end of the "
    "month. We can start in the second week, two people would come to you for three days, and the "
    "travel costs are included. Please tell us by Friday whether the date suits you. Kind regards, the office"
)
PEOPLE = ["Ada", "Ben", "Cem", "Dora", "Eli", "Fay", "Gus", "Hal", "Ida", "Jon", "Kim", "Lea"]


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = utcnow()

        def goes(self, seconds: float) -> None:
            self.now += timedelta(seconds=seconds)

    c = Clock()
    monkeypatch.setattr(router, "_now", lambda: c.now)
    return c


@pytest.fixture
def office(api):
    return api.post("/agents", {"name": "Office", "slug": "office", "risk_level": "low", "agent_type": "rag"})


def asks(api, action="send_email", agent="office", ttl=7200, reason="an address outside", **params):
    return api.post(
        "/approvals",
        {
            "action": action,
            "actor": "office",
            "tenant": "acme",
            "execution": "s-1",
            "params": params,
            "reason": reason,
            "ttl_seconds": ttl,
            **({"agent": agent} if agent else {}),
        },
    )


def mail(api, i: int, **over):
    who = PEOPLE[i % len(PEOPLE)]
    return asks(api, to=f"{who.lower()}{i}@example.org", body=BODY.format(who=who, what=f"job {i}"), **over)


def report(api, i: int, words: int = 100, **over):
    """A mail that has nothing in common with the one before it."""
    return asks(api, to=f"p{i}@example.org", body=" ".join(f"w{i}-{n}" for n in range(words)), **over)


def yes(who, a, decision="approve"):
    return who.post(f"/approvals/{a['id']}/decide", {"decision": decision, "comment": "seen"})


def findings(api):
    return [f for f in api.get("/findings")["items"] if f["kind"] == pace.KIND and f["status"] != "resolved"]


def test_what_is_new_is_compared_with_the_time_there_was(api, reviewer_api, office, clock):
    first, second, third = report(api, 1), report(api, 2), report(api, 3)
    clock.goes(60)
    a = yes(reviewer_api, first)["pace"]
    assert a["had_s"] == 60.0 and a["reading_s"] >= 20 and a["unread"] is False  # since it came in
    clock.goes(2)
    b = yes(reviewer_api, second)["pace"]
    assert b["had_s"] == 2.0 and 20 <= b["reading_s"] <= 21 and b["unread"] is True  # since the one before
    clock.goes(25)
    assert yes(reviewer_api, third)["pace"]["unread"] is False
    assert api.get(f"/approvals/{second['id']}")["pace"] == b  # it stays with the decision
    assert report(api, 4)["pace"] is None  # nothing is said about what nobody decided


def test_only_what_differs_has_to_be_read(api, reviewer_api, office, clock):
    """The same letter to many people: whoever read the first one looks at the name and the address."""
    letters = [mail(api, i) for i in range(4)]
    clock.goes(60)
    yes(reviewer_api, letters[0])
    for a in letters[1:]:
        clock.goes(3)
        p = yes(reviewer_api, a)["pace"]
        assert p["reading_s"] < 3 and p["unread"] is False
    another = mail(reviewer_api, 5)
    clock.goes(3)
    p = yes(api, another)["pace"]  # by somebody who has not read it yet
    assert p["reading_s"] > 10 and p["unread"] is True


def test_what_counts_as_a_word():
    words = pace._words(
        {"to": ["a@x", "b@x"], "note": "two words", "n": 5, "none": None, "deep": {"k": True}}
    )
    assert words.total() == 6  # neither the names of the parameters nor what is empty


def test_per_action_for_everyone_and_per_person_for_an_admin(api, reviewer_api, office, clock):
    mails = [report(api, i) for i in range(6)]
    files = [asks(api, "delete_file", path=f"/old/{i}.txt") for i in range(3)]
    asks(api, "export_contacts", agent=None, ttl=30, list="customers")
    clock.goes(100)
    for a in mails:
        yes(reviewer_api, a)
        clock.goes(2)
    clock.goes(600)
    yes(reviewer_api, files[0], "reject")
    clock.goes(3600)
    yes(reviewer_api, files[1])
    out = api.get("/approvals/pace")
    by = {x["action"]: x for x in out["actions"]}
    assert set(by) == {"send_email", "delete_file", "export_contacts"}
    sent = by["send_email"]
    assert (sent["agent"], sent["decided"], sent["approved"], sent["timed"]) == ("office", 6, 6, 6)
    assert sent["unread"] == 5 and sent["median_s"] == 2.0 and sent["expired"] == 0
    assert (by["delete_file"]["decided"], by["delete_file"]["approved"], by["delete_file"]["unread"]) == (
        2,
        1,
        0,
    )
    assert (by["export_contacts"]["expired"], by["export_contacts"]["decided"]) == (1, 0)
    assert by["export_contacts"]["median_s"] is None and by["export_contacts"]["agent"] is None
    (person,) = out["people"]
    assert (person["decided"], person["approved"], person["busiest_hour"]) == (8, 7, 7)
    assert out["only_yours"] is False
    # the reviewer sees the same actions and their own row; somebody who only reads sees nobody's
    mine = reviewer_api.get("/approvals/pace")
    assert mine["actions"] == out["actions"] and mine["people"] == [person] and mine["only_yours"] is True
    clock.goes(8 * 86400)
    late = api.get("/approvals/pace", params={"days": 7})
    assert late["people"] == [] and {x["action"] for x in late["actions"]} <= {"delete_file"}
    assert api.get("/approvals/pace", params={"days": 30})["people"][0]["decided"] == 8


def test_one_person_does_not_see_anothers_row(api, reviewer_api, office, clock):
    a = report(reviewer_api, 1)
    clock.goes(60)
    yes(api, a)  # by the admin
    assert [x["decided"] for x in api.get("/approvals/pace")["people"]] == [1]
    assert reviewer_api.get("/approvals/pace")["people"] == []


def test_the_agent_gets_one_finding_that_names_nobody(api, reviewer_api, office, clock):
    asked = [report(api, i) for i in range(pace.FEWEST + 3)]
    clock.goes(60)
    for a in asked[: pace.FEWEST]:
        yes(reviewer_api, a)
        clock.goes(2)
    assert findings(api) == []  # the first had a minute, so it is one short
    last = yes(reviewer_api, asked[pace.FEWEST])
    (f,) = findings(api)
    assert f["title"] == "10 of 11 approvals within a day came faster than the request can be read"
    assert f["severity"] == "medium" and f["agent"]["slug"] == "office" and f["occurrences"] == 10
    one = api.get(f"/findings/{f['id']}")
    assert one["evidence"] == {
        "approved": 11,
        "unread": 10,
        "people": 1,
        "median_s": 2.0,
        "until": one["evidence"]["until"],
    }
    assert last["decided_by"] not in str(one)
    clock.goes(2)
    yes(reviewer_api, asked[pace.FEWEST + 1])  # counted in the same one
    assert [x["occurrences"] for x in findings(api)] == [11]
    clock.goes(2)
    yes(reviewer_api, asked[pace.FEWEST + 2], "reject")  # who says no has seen something
    assert [x["occurrences"] for x in findings(api)] == [11]


def test_a_few_quick_ones_among_many_are_no_finding(api, reviewer_api, office, clock):
    asked = [report(api, i, words=20) for i in range(2 * pace.FEWEST + 2)]
    for i, a in enumerate(asked):
        clock.goes(1 if i % 2 else 30)
        yes(reviewer_api, a)
    out = api.get("/approvals/pace")["actions"][0]
    assert (out["decided"], out["unread"]) == (22, 11)
    assert [f["occurrences"] for f in findings(api)] == [11]  # half of them is enough
    resolve = findings(api)[0]
    api.post(f"/findings/{resolve['id']}/resolve", {"note": "talked about it"})
    clock.goes(2 * 86400)  # what was approved the day before yesterday is over
    for i in range(3):
        a = report(api, 100 + i, ttl=7 * 86400)
        clock.goes(1)
        yes(reviewer_api, a)
    assert findings(api) == []


def test_a_request_without_an_agent_and_one_from_before_the_update(api, reviewer_api, office, clock):
    asked = [report(api, i, agent=None) for i in range(pace.FEWEST + 2)]
    clock.goes(60)
    for a in asked:
        yes(reviewer_api, a)
        clock.goes(1)
    assert findings(api) == [] and api.get("/approvals/pace")["actions"][0]["unread"] == 11
    with get_engine().begin() as c:
        c.execute(text("UPDATE approval_requests SET had_ms = NULL, new_words = NULL"))
    row = api.get("/approvals/pace")["actions"][0]
    assert (row["decided"], row["timed"], row["unread"], row["median_s"]) == (12, 0, 0, None)
    assert api.get(f"/approvals/{asked[0]['id']}")["pace"] is None


def test_a_request_that_came_in_after_the_last_decision(api, reviewer_api, office, clock):
    early = report(api, 1)
    clock.goes(60)
    yes(reviewer_api, early)
    clock.goes(600)
    late = report(api, 2)
    clock.goes(3)
    p = yes(reviewer_api, late)["pace"]
    assert p["had_s"] == 3.0 and p["unread"] is True  # not the ten minutes in which nothing was asked


def test_what_was_used_since_is_still_an_approval(api, reviewer_api, office, clock):
    asked = [report(api, i) for i in range(3)]
    clock.goes(60)
    for a in asked:
        yes(reviewer_api, a)
    used, taken_back, _ = asked
    api.post(
        f"/approvals/{used['id']}/consume",
        {k: used[k] for k in ("action", "actor", "tenant", "execution", "params")},
    )
    api.post(f"/approvals/{taken_back['id']}/cancel")
    row = api.get("/approvals/pace")["actions"][0]
    assert (row["decided"], row["approved"]) == (3, 3)


def test_each_agent_is_counted_for_itself(api, reviewer_api, office, clock):
    api.post("/agents", {"name": "Files", "slug": "files", "risk_level": "low", "agent_type": "rag"})
    asked = [report(api, i, agent="files" if i % 2 else "office") for i in range(2 * pace.FEWEST)]
    clock.goes(60)
    for a in asked:
        yes(reviewer_api, a)
        clock.goes(2)
    # 19 too fast in all, ten of them for the one that was not first
    assert [(f["agent"]["slug"], f["occurrences"]) for f in findings(api)] == [("files", 10)]


def test_most_have_to_be_too_fast(api, reviewer_api, office, clock):
    asked = [report(api, i, words=20) for i in range(3 * pace.FEWEST)]
    for i, a in enumerate(asked):
        clock.goes(30 if i % 3 else 1)
        yes(reviewer_api, a)
    row = api.get("/approvals/pace")["actions"][0]
    assert (row["decided"], row["unread"]) == (30, 10) and findings(api) == []


def test_a_quick_no_opens_nothing(api, reviewer_api, office, clock):
    asked = [report(api, i) for i in range(pace.FEWEST + 2)]
    clock.goes(60)
    for a in asked[:-1]:
        yes(reviewer_api, a)
        clock.goes(1)
    (f,) = findings(api)
    api.post(f"/findings/{f['id']}/resolve", {"note": "talked about it"})
    assert yes(reviewer_api, asked[-1], "reject")["pace"]["unread"] is True
    assert findings(api) == []


def test_another_workspace_has_nothing_to_do_with_it(api, reviewer_api, office, clock):
    first, second = report(api, 1), report(api, 2)
    clock.goes(60)
    me = yes(reviewer_api, first)["decided_by"]
    clock.goes(30)
    with get_engine().begin() as c:  # the same person decides the same letter elsewhere, a moment before
        other = c.execute(
            text(
                "INSERT INTO workspaces (id, name, slug, created_at) "
                "VALUES (gen_random_uuid(), 'Other', 'other', now()) RETURNING id"
            )
        ).scalar()
        c.execute(
            text(
                "INSERT INTO approval_requests (id, workspace_id, action, actor, tenant, execution, params, "
                "binding_digest, reason, state, requested_by, expires_at, decided_by, decided_at, had_ms, "
                "new_words, created_at) SELECT gen_random_uuid(), :w, 'elsewhere', actor, tenant, execution, "
                "params, binding_digest, reason, 'APPROVED', requested_by, expires_at, :me, :at, 1, 99, "
                "created_at FROM approval_requests WHERE id = :i"
            ),
            {"w": other, "me": me, "at": clock.now, "i": second["id"]},
        )
    clock.goes(1)
    p = yes(reviewer_api, second)["pace"]
    assert p["had_s"] == 31.0 and p["reading_s"] > 20
    out = api.get("/approvals/pace")
    assert [x["action"] for x in out["actions"]] == ["send_email"]
    assert [(x["person"], x["decided"], x["busiest_hour"]) for x in out["people"]] == [(me, 2, 2)]


def test_many_at_once_are_one_after_the_other(client, api, office, monkeypatch):
    """Somebody who lets a script approve eight at once has not had the whole time for each of them."""
    asked = [report(api, i) for i in range(8)]
    with get_engine().begin() as c:
        c.execute(text("UPDATE approval_requests SET created_at = created_at - interval '1 hour'"))
    gate, failed, noted = threading.Barrier(8, timeout=WAIT_S), [], pace.note

    def slowly(*args):  # so that they meet, whatever the machine does
        noted(*args)
        time.sleep(0.1)

    monkeypatch.setattr(pace, "note", slowly)

    def go(a):
        who = api_for(client, REVIEWER)
        gate.wait()
        try:
            yes(who, a)
        except Exception as exc:  # noqa: BLE001
            failed.append(exc)

    threads = [threading.Thread(target=go, args=(a,)) for a in asked]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not failed
    row = api.get("/approvals/pace")["actions"][0]
    assert (row["decided"], row["unread"]) == (8, 7)  # only the first had the hour


def test_what_is_asked_wrongly(client, api):
    for days in (0, 366, "x"):
        with pytest.raises(ApiError) as exc:
            api.get("/approvals/pace", params={"days": days})
        assert exc.value.status == 422
    assert api_for(client, ADMIN).get("/approvals/pace")["actions"] == []
