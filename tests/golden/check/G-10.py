"""G-10 by arithmetic only (spec 8.2): a volume-cap partial fill carried over for 3 sessions.

Run it: `uv run python tests/golden/check/G-10.py` prints ADV, the cap and the order's four
quantities per session. No loops, classes or engine imports
(`tests/golden/test_handcalc_self.py`). Exact fractions, so no float product loses a share.
"""

from fractions import Fraction
from math import floor
from operator import itemgetter
from typing import Any

REQUESTED = 1_200  # shares, a market buy at=open, tif=gtc
PRICE = 10_000  # won, every bar's open
CAPITAL = 100_000_000  # won; zero costs
ETA, PSI = Fraction(5, 100), Fraction(10, 100)  # max_participation, max_bar_participation
VOLUME_BEFORE = 10_000  # each of sessions -19..0
VOLUME_1, VOLUME_2, VOLUME_3 = 10_000, 3_000, 10_000

# ADV_t: the mean volume over t-20..t-1 (5.6.6), all traded here; never session t's own volume.
adv_1 = Fraction(20 * VOLUME_BEFORE, 20)  # sessions -19..0
adv_2 = Fraction(19 * VOLUME_BEFORE + VOLUME_1, 20)  # sessions -18..1
adv_3 = Fraction(18 * VOLUME_BEFORE + VOLUME_1 + VOLUME_2, 20)  # sessions -17..2
assert adv_3.denominator == 1, "ADV in session 3 is a whole number of shares"


def cap(adv: Fraction, volume: int) -> tuple[int, str]:
    """q_max = floor_lot(min(eta x ADV, psi x volume)), lot 1, and the term that is smaller."""
    by_adv, by_volume = ETA * adv, PSI * volume
    return floor(min(by_adv, by_volume)), "adv" if by_adv < by_volume else "bar_volume"


cap_1, bound_1 = cap(adv_1, VOLUME_1)
cap_2, bound_2 = cap(adv_2, VOLUME_2)
cap_3, bound_3 = cap(adv_3, VOLUME_3)
# The cap bounds what remains, not the whole order (5.6.6): fill = min(remaining, cap).
fill_1 = min(REQUESTED, cap_1)
fill_2 = min(REQUESTED - fill_1, cap_2)
fill_3 = min(REQUESTED - fill_1 - fill_2, cap_3)
assert cap_3 > REQUESTED - fill_1 - fill_2, "the last cap is above the remainder (#1080)"
assert fill_1 + fill_2 + fill_3 == REQUESTED, "the order fills in full in session 3"
cash_1 = CAPITAL - fill_1 * PRICE
cash_2 = cash_1 - fill_2 * PRICE
cash_3 = cash_2 - fill_3 * PRICE


def row(session: int, adv: Fraction, cap_bound: tuple[int, str], fill: int, filled: int,
        cash: int) -> dict[str, Any]:  # fmt: skip
    remaining = REQUESTED - filled  # nothing is cancelled: requested = filled + 0 + remaining
    return {"session": session, "adv": int(adv), "cap": cap_bound[0], "bound_by": cap_bound[1],
            "fill_qty": fill, "fill_price": PRICE, "filled_qty": filled, "cancelled_qty": 0,
            "remaining_qty": remaining,
            "status": "PARTIALLY_FILLED" if remaining else "FILLED",
            "event": "blocked(capacity)" if remaining else None, "cash_minor": cash}  # fmt: skip


ROWS = (
    row(1, adv_1, (cap_1, bound_1), fill_1, fill_1, cash_1),
    row(2, adv_2, (cap_2, bound_2), fill_2, fill_1 + fill_2, cash_2),
    row(3, adv_3, (cap_3, bound_3), fill_3, fill_1 + fill_2 + fill_3, cash_3),
)
COLUMNS = tuple(ROWS[0])


def line(values: Any) -> str:
    return ("{!s:>7} {!s:>6} {!s:>5} {!s:<10} {!s:>8} {!s:>10} {!s:>10} {!s:>13} {!s:>13} "
            "{!s:<16} {!s:<17} {!s:>10}").format(*values)  # fmt: skip


if __name__ == "__main__":
    print(line(COLUMNS))
    print(line(itemgetter(*COLUMNS)(ROWS[0])))
    print(line(itemgetter(*COLUMNS)(ROWS[1])))
    print(line(itemgetter(*COLUMNS)(ROWS[2])))
