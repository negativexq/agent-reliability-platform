"""What was done within the last hour, day or week, whatever session did it (ADR-0059).

A period is cut into `SLOTS` parts, and what a call adds goes into the part of now. A part counts until all of
it has left the period, so a call counts for at most 1/288 longer than it has to: five minutes of a day. What
is kept stays small that way, however many calls there are.
"""

import hashlib
import hmac
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from agentrel_guardrails.policy import Total

SLOTS = 288
PERIOD_S = {"hour": 3600, "day": 86400, "week": 7 * 86400}
KEEP_S = 2 * PERIOD_S["week"]  # one that nothing was added to for so long is empty
MAX_TRIES = 20


def key_of(name: str, total: Total, who: str | None, secret: bytes) -> str:
    """Under what a total is kept. Whom it is for is hashed with a secret: customer numbers can be guessed."""
    whose = hmac.new(secret, str(who).encode(), "sha256").hexdigest() if total.each else ""
    return hashlib.sha256(f"{name}\0{total.per}\0{whose}".encode()).hexdigest()


@dataclass
class Ledger:
    """One total for one agent or one customer. `slots`: number of the part -> what was added in it."""

    per: str
    slots: dict[int, Decimal] = field(default_factory=dict)

    @property
    def width(self) -> float:
        return PERIOD_S[self.per] / SLOTS

    def used(self, now: float) -> Decimal:
        # a part that is still to come is of a clock that was set back since: it counts
        return sum((n for s, n in self.slots.items() if self.until(s) > now), Decimal(0))

    def until(self, slot: int) -> float:
        """When what was added in this part has left the period."""
        return (slot + 1) * self.width + PERIOD_S[self.per]

    def add(self, now: float, n: Decimal) -> int:
        self.slots = {s: v for s, v in self.slots.items() if self.until(s) > now}
        slot = int(now // self.width)
        self.slots[slot] = self.slots.get(slot, Decimal(0)) + n
        return slot

    def take_back(self, slot: int, n: Decimal) -> None:
        if slot in self.slots:
            self.slots[slot] = max(self.slots[slot] - n, Decimal(0))

    def body(self) -> dict[str, Any]:
        return {"slots": {str(s): format(n, "f") for s, n in self.slots.items() if n}}


def read(per: str, doc: Any) -> Ledger | None:
    """What `Ledger.body` made. None: it cannot be read, which is not the same as nothing done."""
    try:
        slots = {int(s): Decimal(n) for s, n in doc["slots"].items()}
    except (KeyError, TypeError, ValueError, AttributeError, InvalidOperation):
        return None
    return Ledger(per, slots) if all(n.is_finite() and n >= 0 for n in slots.values()) else None


@dataclass
class Taken:
    """What one call has added, so that it can be taken back when it turns out that nothing was done."""

    credential: str
    session: str
    once: str  # tool and idempotency key, "" without one
    into: Mapping[str, tuple[str, int, str]]  # the total's key -> its period, the slot and the amount

    def entry(self) -> dict[str, Any]:
        return {
            "credential": self.credential,
            "session": self.session,
            "once": self.once,
            "into": {k: list(v) for k, v in self.into.items()},
        }


def taken(entry: Mapping[str, Any]) -> Taken:
    into = {str(k): (str(per), int(slot), str(n)) for k, (per, slot, n) in entry["into"].items()}
    return Taken(str(entry["credential"]), str(entry["session"]), str(entry["once"]), into)
