"""G-11 by arithmetic only (spec 8.2): a new listing's ADV is unknown, so its buy is blocked.

Run it: `uv run python tests/golden/check/G-11.py` prints, per fill session, how many sessions
the ADV counts, the cap and the order. No loops, classes or engine imports
(`tests/golden/test_handcalc_self.py`). Exact fractions.
"""

from fractions import Fraction
from math import floor
from operator import itemgetter
from typing import Any

REQUESTED = 100  # shares, a market buy at=open, tif=gtc, made at session 10's decision
PRICE = 10_000  # won, every traded bar
CAPITAL = 10_000_000  # won; zero costs
ETA, PSI = Fraction(5, 100), Fraction(10, 100)  # max_participation, max_bar_participation
ADV_MIN_OBS = 10
VOLUME = 10_000  # each traded session; session 4 halted, session 6 no_trade with volume 0

# 5.6.6: ADV_t counts the sessions of t-20..t-1 that are traded or no_trade (volume 0); halted
# and missing ones stay out; the fill session t never counts (INV-01). The listing starts at 1.
traded_before_11 = 8  # sessions 1, 2, 3, 5, 7, 8, 9, 10
no_trade_before_11 = 1  # session 6
counted_11 = traded_before_11 + no_trade_before_11
assert counted_11 < ADV_MIN_OBS, "session 11: ADV unknown, blocked(capacity_unknown)"
counted_12 = counted_11 + 1  # session 11 traded
assert counted_12 >= ADV_MIN_OBS, "session 12: ADV known"
adv_12 = Fraction((traded_before_11 + 1) * VOLUME + no_trade_before_11 * 0, counted_12)
assert adv_12.denominator == 1
cap_12 = floor(min(ETA * adv_12, PSI * VOLUME))
fill_12 = min(REQUESTED, cap_12)
assert fill_12 == REQUESTED, "the cap is above the order in session 12"

COLUMNS = ("session", "adv_sessions", "adv", "cap", "event", "fill_qty", "fill_price",
           "filled_qty", "cancelled_qty", "remaining_qty", "status", "cash_minor")  # fmt: skip
ROWS = (
    {"session": 11, "adv_sessions": counted_11, "adv": None, "cap": None,
     "event": "blocked(capacity_unknown)", "fill_qty": 0, "fill_price": None, "filled_qty": 0,
     "cancelled_qty": 0, "remaining_qty": REQUESTED, "status": "ACCEPTED",
     "cash_minor": CAPITAL},
    {"session": 12, "adv_sessions": counted_12, "adv": int(adv_12), "cap": cap_12,
     "event": None, "fill_qty": fill_12, "fill_price": PRICE, "filled_qty": fill_12,
     "cancelled_qty": 0, "remaining_qty": REQUESTED - fill_12, "status": "FILLED",
     "cash_minor": CAPITAL - fill_12 * PRICE},
)  # fmt: skip


def line(values: Any) -> str:
    return ("{!s:>7} {!s:>12} {!s:>5} {!s:>4} {!s:<26} {!s:>8} {!s:>10} {!s:>10} {!s:>13} "
            "{!s:>13} {!s:<9} {!s:>10}").format(*values)  # fmt: skip


if __name__ == "__main__":
    print(line(COLUMNS))
    print(line(itemgetter(*COLUMNS)(ROWS[0])))
    print(line(itemgetter(*COLUMNS)(ROWS[1])))
