"""G-113 by arithmetic only (spec 8.2): a new listing's first session has no price limits.

Run it: `uv run python tests/golden/check/G-113.py` prints the limits and the buy per session
under `adv_min_obs` 1 and under the default 10. No loops, classes or engine imports
(`tests/golden/test_handcalc_self.py`). Exact fractions.
"""

from fractions import Fraction
from math import ceil, floor
from operator import itemgetter
from typing import Any

PCT = Fraction(30, 100)
TOL = Fraction(5, 1000)  # [execution] kr_limit_tolerance, the default
QTY = 100  # shares, a market buy at=open made before the first session
VOLUME = 100_000  # each session
ETA, PSI = Fraction(5, 100), Fraction(10, 100)  # the 5.6.6 defaults
OPEN_1, CLOSE_1 = 20_000, 26_000  # first session (2024-05-02); offer price 10,000
OPEN_2 = 30_000

# Session 1: no reference_price and no previous close, so no U or D (5.6.5); no session before
# it, so ADV is unknown under any adv_min_obs >= 1: blocked(capacity_unknown), new_listing.
# Session 2 is not the first: new_listing is false, never null (5.6.5), and
# new_listing_blocks counts the first session's block only. ref = session 1's close. U snapped
# down to the 50-won grid (20,000 to 50,000), D up to the 10-won grid (5,000 to 20,000).
up, down = CLOSE_1 * (1 + PCT), CLOSE_1 * (1 - PCT)
U_2, D_2 = floor(up / 50) * 50, ceil(down / 10) * 10
assert 20_000 <= up < 50_000, "U's band: the 50-won grid"
assert 5_000 <= down < 20_000, "D's band: the 10-won grid"
assert OPEN_2 < U_2 * (1 - TOL), "session 2: the open buy is not near U"
# adv_min_obs = 1: session 2 counts one session; ADV = 100,000, cap = min(5,000, 10,000).
cap_2 = floor(min(ETA * VOLUME, PSI * VOLUME))
assert cap_2 >= QTY
SESSIONS_BEFORE_2 = 1
assert SESSIONS_BEFORE_2 < 10, "under the default adv_min_obs 10, session 2 is blocked again"

COLUMNS = ("adv_min_obs", "session", "up_limit", "down_limit", "event", "new_listing",
           "fill_qty", "fill_price", "new_listing_blocks")  # fmt: skip
FIRST: dict[str, Any] = {"session": 1, "up_limit": None, "down_limit": None,
                         "event": "blocked(capacity_unknown)", "new_listing": True,
                         "fill_qty": 0, "fill_price": None, "new_listing_blocks": 1}  # fmt: skip
ROWS = (
    {"adv_min_obs": 1} | FIRST,
    {"adv_min_obs": 1, "session": 2, "up_limit": U_2, "down_limit": D_2, "event": None,
     "new_listing": False, "fill_qty": QTY, "fill_price": OPEN_2, "new_listing_blocks": 1},
    {"adv_min_obs": 10} | FIRST,
    {"adv_min_obs": 10, "session": 2, "up_limit": U_2, "down_limit": D_2,
     "event": "blocked(capacity_unknown)", "new_listing": False, "fill_qty": 0,
     "fill_price": None, "new_listing_blocks": 1},
)  # fmt: skip


def line(values: Any) -> str:
    return ("{!s:>11} {!s:>7} {!s:>8} {!s:>10} {!s:<26} {!s:<11} {!s:>8} {!s:>10} "
            "{!s:>18}").format(*values)  # fmt: skip


if __name__ == "__main__":
    print(line(COLUMNS))
    print("\n".join(map(line, map(itemgetter(*COLUMNS), ROWS))))
