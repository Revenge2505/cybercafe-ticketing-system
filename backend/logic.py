"""Business rules for Cyber Counter.

Everything here is a pure function: no database, no clock, no Flask.
Times are milliseconds since the epoch and money is whole rupees (int),
so the rules can be unit-tested with plain numbers.
"""
import math
import random

MINUTE = 60_000
DAY = 86_400_000
GRACE_MINUTES = 2          # free minutes after time runs out before over-time is charged
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I/L, easy to read aloud


def end_of(started_at: int, paid_minutes: int) -> int:
    """When a session's paid time runs out."""
    return started_at + paid_minutes * MINUTE


def overtime_minutes(started_at: int, paid_minutes: int, now: int) -> int:
    """Billable minutes past the end, after the grace period."""
    over = (now - end_of(started_at, paid_minutes)) // MINUTE
    return max(0, over - GRACE_MINUTES)


def overtime_charge(minutes_over: int, base_price: int, base_minutes: int) -> int:
    """Suggested over-time charge: the per-minute rate of the shortest plan,
    rounded up to the next ₹5 so the counter never handles odd change."""
    if minutes_over <= 0 or base_minutes <= 0:
        return 0
    raw = minutes_over * base_price / base_minutes
    return int(math.ceil(raw / 5) * 5)


def unused_minutes(started_at: int, paid_minutes: int, now: int) -> int:
    """Whole minutes left when a session ends early (returned to a ticket)."""
    return max(0, (end_of(started_at, paid_minutes) - now) // MINUTE)


def overlaps(a_start: int, a_minutes: int, b_start: int, b_minutes: int) -> bool:
    """True if two time ranges share any moment. Touching ends do not overlap."""
    return a_start < b_start + b_minutes * MINUTE and b_start < a_start + a_minutes * MINUTE


def amount_after_advance(price: int, advance: int) -> int:
    """What is left to collect once a booking advance is used."""
    return max(0, price - advance)


def new_ticket_code(taken, rng=random) -> str:
    """A fresh code like CC-7K3P that is not in `taken`."""
    while True:
        code = "CC-" + "".join(rng.choice(CODE_ALPHABET) for _ in range(4))
        if code not in taken:
            return code
