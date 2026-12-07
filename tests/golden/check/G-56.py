"""G-56 by arithmetic only (spec 8.2, 5.6.6): that session's volume caps the fill.

Run it: `uv run python tests/golden/check/G-56.py` prints, per fill session, ADV, the cap, the
quantity filled and the quantity carried over: the carry-over line (200 filled and 49,800
carried in session 1, then 47,505 and 2,295) and the contrast line (50,000 when that session's
volume is 1,000,000). No loops, classes or engine imports (`tests/golden/test_handcalc_self.py`).
Exact fractions, so no float product loses a share.
"""

from fractions import Fraction
from math import floor
from operator import itemgetter
from typing import Any

REQUESTED = 50_000  # shares, a market buy at=open, tif=gtc
PRICE = 10_000  # won, every bar's open
CAPITAL = 1_000_000_000  # won; zero costs
ETA, PSI = Fraction(5, 100), Fraction(10, 100)  # max_participation, max_bar_participation
VOLUME_BEFORE = 1_000_000  # each of sessions -19..0
VOLUME_1, VOLUME_LATER = 2_000, 1_000_000  # session 1; sessions 2 and 3, and the contrast's 1

# ADV_t: the mean volume over t-20..t-1 (5.6.6), all traded here; never session t's own volume.
adv_1 = Fraction(20 * VOLUME_BEFORE, 20)  # sessions -19..0
adv_2 = Fraction(19 * VOLUME_BEFORE + VOLUME_1, 20)  # sessions -18..1
adv_3 = Fraction(18 * VOLUME_BEFORE + VOLUME_1 + VOLUME_LATER, 20)  # sessions -17..2
assert adv_2.denominator == 1, "ADV in session 2 is a whole number of shares"


def capacity(adv: Fraction, volume: int) -> dict[str, Any]:
    """q_max = floor_lot(min(eta x ADV, psi x volume)), lot 1, and which term is smaller."""
    by_adv, by_volume = ETA * adv, PSI * volume
    assert by_adv != by_volume, "no tie in this case"
    return {"adv": int(adv), "cap": floor(min(by_adv, by_volume)),
            "smaller_term": "adv" if by_adv < by_volume else "bar_volume"}  # fmt: skip


def row(line: str, session: int, capped: dict[str, Any], before: int,
        cash_before: int) -> dict[str, Any]:  # fmt: skip
    """The session's fill: what remains before it, within the cap (5.6.6)."""
    left = REQUESTED - before
    fill = min(left, capped["cap"])
    remaining = left - fill  # nothing is cancelled: requested = filled + 0 + remaining
    held_by_cap = remaining > 0
    return {"line": line, "session": session} | capped | {
        "capacity_bound_reason": capped["smaller_term"] if held_by_cap else None,
        "fill_qty": fill, "filled_qty": before + fill, "cancelled_qty": 0,
        "remaining_qty": remaining, "status": "PARTIALLY_FILLED" if remaining else "FILLED",
        "event": "blocked(capacity)" if held_by_cap else None,
        "cash_minor": cash_before - fill * PRICE}  # fmt: skip


s1 = row("carry_over", 1, capacity(adv_1, VOLUME_1), 0, CAPITAL)
s2 = row("carry_over", 2, capacity(adv_2, VOLUME_LATER), s1["filled_qty"], s1["cash_minor"])
s3 = row("carry_over", 3, capacity(adv_3, VOLUME_LATER), s2["filled_qty"], s2["cash_minor"])
contrast = row("contrast", 1, capacity(adv_1, VOLUME_LATER), 0, CAPITAL)
assert (s1["fill_qty"], s1["remaining_qty"]) == (200, 49_800), "8.2: 200 filled, 49,800 carried"
assert s3["filled_qty"] == REQUESTED, "the order fills in full in session 3"
assert contrast["fill_qty"] == ETA * adv_1, "the contrast fills the ADV term's 50,000"

ROWS = (s1, s2, s3, contrast)
COLUMNS = ("line", "session", "adv", "cap", "fill_qty", "remaining_qty", "status")


def line(values: Any) -> str:
    return "{!s:<11} {!s:>7} {!s:>8} {!s:>6} {!s:>8} {!s:>13} {!s:<16}".format(*values)


if __name__ == "__main__":
    print(line(COLUMNS))
    print(line(itemgetter(*COLUMNS)(ROWS[0])))
    print(line(itemgetter(*COLUMNS)(ROWS[1])))
    print(line(itemgetter(*COLUMNS)(ROWS[2])))
    print(line(itemgetter(*COLUMNS)(ROWS[3])))
