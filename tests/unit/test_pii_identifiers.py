"""Digits inside identifiers are not personal data: a UUID or a hex digest whose digits happen to
form a Luhn-valid run or a phone-shaped run is left as it is, so ids survive masking and still
parse. Values standing on their own are still found. Synthetic data only."""

import hashlib
import random
import time
import uuid

import pytest
from agentrel_api.modules.tracing.normalize import mask_pii
from agentrel_guardrails import pii

ALL = list(pii.PII_TYPES)
CARD = "4111111111111111"
TCKN = "10000000146"  # checksum-valid, fabricated
IBAN = "TR33 0006 1005 1978 6457 8413 26"  # documentation example


@pytest.mark.parametrize(
    "ident",
    [
        "e7232719-4966-4395-8ef4-429eafb8c452",  # 13 digits across groups pass Luhn
        "d781e0c5-90a9-4b79-941c-5965681518cb",  # 5965681518: shaped like a mobile number
        "c0c7648f-91a3-4955-b265-5785539310aa",
        "E7232719-4966-4395-8EF4-429EAFB8C452",  # upper case
        "sha256:ab" + CARD + "cd" + "0" * 44,  # a digest with a card-shaped run inside
        "a" + "5551234567" + "f" * 21,  # a hex token with a phone-shaped run
    ],
)
def test_digits_inside_an_identifier_are_not_personal_data(ident):
    assert pii.detect(ident, ALL) == []
    assert pii.mask(f'{{"judge_version_id": "{ident}"}}', ALL)[0] == f'{{"judge_version_id": "{ident}"}}'


def test_random_ids_and_digests_are_never_masked():
    rng = random.Random(7)
    ids = [str(uuid.UUID(int=rng.getrandbits(128), version=4)) for _ in range(20_000)]
    digests = [hashlib.sha256(str(i).encode()).hexdigest() for i in range(5_000)]
    hits = [x for x in ids + digests if pii.detect(x, ALL)]
    assert hits == []


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        (f"kart:{CARD}.", "credit_card"),
        (f"({CARD})", "credit_card"),
        ("4111 1111 1111 1111", "credit_card"),
        ("4111-1111-1111-1111", "credit_card"),
        (f"#{CARD}", "credit_card"),
        (CARD, "credit_card"),  # all digits: a card, not a hex id
        (f"tc={TCKN};", "tr_national_id"),
        (f"iban {IBAN}", "iban"),
        ("tel +90 532 000 00 00", "phone"),
        ("tel:05320000000", "phone"),
        ("ayse.k@example.com", "email"),
    ],
)
def test_values_standing_on_their_own_are_still_found(text, kind):
    assert [m.type for m in pii.detect(text, ALL)] == [kind]


def test_an_id_next_to_a_real_value_leaves_the_id_and_masks_the_value():
    ident = "e7232719-4966-4395-8ef4-429eafb8c452"
    out, found = pii.mask(f"run {ident} card {CARD}", ALL)
    assert ident in out and CARD not in out and [m.type for m in found] == ["credit_card"]


@pytest.mark.parametrize("before", ["", "order-", "-", "no.", "card_"])
@pytest.mark.parametrize("gap", ["", " ", "-", ".", "_", "\u00a0", "\u202f", "  ", " - "])
def test_a_card_is_found_however_it_is_written(before, gap):
    text = f"{before}{gap.join(['4111'] * 1 + ['1111'] * 3)} ok"
    masked, found = pii.mask(text)
    assert [m.type for m in found] == ["credit_card"] and masked == f"{before}************1111 ok"


@pytest.mark.parametrize("gap", ["", " ", "-", ".", "\u00a0"])
@pytest.mark.parametrize("case", [str.upper, str.lower])
def test_an_iban_is_found_however_it_is_written(gap, case):
    text = f"to {case(gap.join(IBAN.split()))} please send 25"
    masked, found = pii.mask(text)
    assert [m.type for m in found] == ["iban"] and masked.endswith(" please send 25")


@pytest.mark.parametrize("text", ["100 000 001 46", "100-000-001-46", "100.000.001.46"])
def test_a_national_id_in_groups_is_found(text):
    assert [m.type for m in pii.detect(text)] == ["tr_national_id"]


def test_the_end_of_a_long_text_is_read_too():
    text = "a b " * 100_000 + CARD
    assert pii.mask(text)[0].endswith("************1111")
    started = time.perf_counter()
    assert len(pii.detect(f"{CARD} {IBAN} x@y.io " * 5_000, ALL)) == 15_000
    assert time.perf_counter() - started < 5  # not with the square of the length


def test_prose_and_measurements_are_left_alone():
    text = "de12 of the items were sent. 1234.5678 9012.3456, 2026-12-23 10:11:12.123, v1.2.3-4567, "
    assert pii.detect(text + "10.0.0.1:8000", ALL) == []


def test_keys_are_masked_like_values():
    found = []
    masked = mask_pii({"by_card": {CARD: 1, "4111-1111-1111-1111": 2}, "session.id": "s"}, "", found)
    assert CARD not in str(masked) and "4111-1111" not in str(masked)
    assert sorted(masked["by_card"].values()) == [1, 2] and masked["session.id"] == "s"  # neither is lost
    assert {m["path"] for m in found} == {"by_card"}
