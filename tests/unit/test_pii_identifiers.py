"""Digits inside identifiers are not personal data: a UUID or a hex digest whose digits happen to
form a Luhn-valid run or a phone-shaped run is left as it is, so ids survive masking and still
parse. Values standing on their own are still found. Synthetic data only."""

import hashlib
import random
import uuid

import pytest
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
