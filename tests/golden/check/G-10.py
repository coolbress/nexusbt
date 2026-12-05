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


def capacity(adv: Fraction, volume: int) -> dict[str, Any]:
    """q_max = floor_lot(min(eta x ADV, psi x volume)), lot 1, and which term is smaller."""
    by_adv, by_volume = ETA * adv, PSI * volume
    assert by_adv != by_volume, "no tie in this case"
    return {"adv": int(adv), "cap": floor(min(by_adv, by_volume)),
            "smaller_term": "adv" if by_adv < by_volume else "bar_volume"}  # fmt: skip


cap_1 = capacity(adv_1, VOLUME_1)
cap_2 = capacity(adv_2, VOLUME_2)
cap_3 = capacity(adv_3, VOLUME_3)
# The cap bounds what remains, not the whole order (5.6.6): fill = min(remaining, cap).
fill_1 = min(REQUESTED, cap_1["cap"])
fill_2 = min(REQUESTED - fill_1, cap_2["cap"])
fill_3 = min(REQUESTED - fill_1 - fill_2, cap_3["cap"])
assert cap_3["cap"] > REQUESTED - fill_1 - fill_2, "the last cap is above the remainder (#1080)"
assert fill_1 + fill_2 + fill_3 == REQUESTED, "the order fills in full in session 3"
cash_1 = CAPITAL - fill_1 * PRICE
cash_2 = cash_1 - fill_2 * PRICE
cash_3 = cash_2 - fill_3 * PRICE


def row(session: int, capped: dict[str, Any], fill: int, filled: int, cash: int) -> dict[str, Any]:
    remaining = REQUESTED - filled  # nothing is cancelled: requested = filled + 0 + remaining
    # The cap is the only thing that holds the order back here: when it binds, the part above it
    # is the session's blocked event, `capacity` (5.6.2 "Why an order did not fill").
    held_by_cap = remaining > 0 and fill == capped["cap"]
    assert held_by_cap or remaining == 0
    return {"session": session} | capped | {
        "fill_qty": fill, "fill_price": PRICE, "filled_qty": filled, "cancelled_qty": 0,
        "remaining_qty": remaining, "status": "PARTIALLY_FILLED" if remaining else "FILLED",
        "event": "blocked(capacity)" if held_by_cap else None, "cash_minor": cash}  # fmt: skip


ROWS = (
    row(1, cap_1, fill_1, fill_1, cash_1),
    row(2, cap_2, fill_2, fill_1 + fill_2, cash_2),
    row(3, cap_3, fill_3, fill_1 + fill_2 + fill_3, cash_3),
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
