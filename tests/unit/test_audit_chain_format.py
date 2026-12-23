"""The audit log's hash chain (ADR-0033), without a database: what the check finds."""

import copy

import pytest
from agentrel_guardrails.attestation import private_key
from agentrel_guardrails.audit_chain import GENESIS, Entry, link, sign_checkpoint, verify

KEY = private_key("AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=")  # test vector: bytes 0..31
OTHER = private_key("HxwdHh8AAQIDBAUGBwgJCgsMDQ4PEBESExQVFhcYGRo=")
KEYS = {"k": KEY.public_key()}


def chain(texts):
    out, prev = [], GENESIS
    for i, t in enumerate(texts, 1):
        prev = link(prev, t)
        out.append(Entry(i, prev, t))
    return out


LOG = chain([f"entry {i}" for i in range(1, 11)])


def at(log, seq, key=KEY, key_id="k", workspace="w"):
    return sign_checkpoint(workspace, seq, log[seq - 1].hash, "2026-12-22T00:00:00+00:00", key_id, key)


def kinds(r):
    return [(p["kind"], p["seq"]) for p in r.problems]


def test_an_untouched_log_is_intact_and_says_up_to_where_it_is_signed():
    r = verify(LOG, [at(LOG, 4), at(LOG, 8)], KEYS, "w")
    assert (r.status, r.entries, r.signed_seq, r.head) == ("intact", 10, 8, LOG[-1].hash)


def test_nothing_to_check_is_not_intact():
    assert verify([], [], {}, "w").status == "empty"
    assert kinds(verify([], [at(LOG, 8)], KEYS, "w")) == [("cut_off", 8)]


@pytest.mark.parametrize(
    ("tampered", "found"),
    [
        ([*LOG[:4], Entry(5, LOG[4].hash, "changed"), *LOG[5:]], [("changed", 5)]),
        # the hash is changed too: now the next one does not fit
        ([*LOG[:4], Entry(5, link(LOG[3].hash, "x"), "x"), *LOG[5:]], [("changed", 6)]),
        ([*LOG[:4], Entry(5, LOG[4].hash, None), *LOG[5:]], [("missing", 5)]),
        ([*LOG[:4], *LOG[6:]], [("missing", 5)]),
        (LOG[1:], [("missing", 1)]),
    ],
)
def test_what_was_changed_is_named(tampered, found):
    r = verify(tampered, [], {}, "w")
    assert r.status == "broken" and kinds(r) == found


def test_a_log_computed_anew_or_cut_off_needs_a_checkpoint_to_be_noticed():
    anew = chain(["forged" if i == 3 else f"entry {i}" for i in range(1, 11)])
    assert verify(anew, [], KEYS, "w").status == "intact"  # the limit of a chain alone
    assert kinds(verify(anew, [at(LOG, 8)], KEYS, "w")) == [("rewritten", 8)]
    assert verify(LOG[:6], [], KEYS, "w").status == "intact"
    assert kinds(verify(LOG[:6], [at(LOG, 8)], KEYS, "w")) == [("cut_off", 8)]


def test_a_checkpoint_has_to_be_ours():
    forged = at(LOG, 8, key=OTHER)
    assert kinds(verify(LOG, [forged], KEYS, "w")) == [("bad_checkpoint", 0)]
    assert kinds(verify(LOG, [at(LOG, 8, workspace="v")], KEYS, "w")) == [("bad_checkpoint", 0)]
    broken = copy.deepcopy(at(LOG, 8))
    broken["payload"] = "e30="
    assert kinds(verify(LOG, [broken, "junk"], KEYS, "w")) == [("bad_checkpoint", 0)] * 2
    r = verify(LOG, [at(LOG, 8, key_id="gone")], KEYS, "w")  # nobody can say: not a pass
    assert (r.status, r.unknown_keys, r.signed_seq) == ("incomplete", ["gone"], 0)


def test_the_list_of_problems_is_bounded_and_the_count_is_not():
    r = verify([Entry(i, "0" * 64, "x") for i in range(1, 201)], [], {}, "w")
    assert r.problem_count == 200 and len(r.problems) == 50
