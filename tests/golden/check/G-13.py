"""G-13 by arithmetic only (spec 8.2): Korean price limits block an open buy and a close sell.

Run it: `uv run python tests/golden/check/G-13.py` prints the limits and the order per session.
No loops, classes or engine imports (`tests/golden/test_handcalc_self.py`). Exact fractions.
"""

from fractions import Fraction
from math import ceil, floor
from operator import itemgetter
from typing import Any

PCT = Fraction(30, 100)  # the KR pack's KOSPI limit ratio from 2015-06-15 (2024 sessions)
TOL = Fraction(5, 1000)  # [execution] kr_limit_tolerance, the pack's open_tolerance
QTY = 100  # shares, each order


def tick(price: Fraction) -> int:
    """The KR tick of the band the price is in (pack tick table from 2023-01-25)."""
    assert price < 50_000, "the prices of this case stay below 50,000 won"
    return 1 if price < 2_000 else 5 if price < 5_000 else 10 if price < 20_000 else 50


def limits(ref: int) -> tuple[int, int]:
    """U = ref x (1 + pct) snapped down, D = ref x (1 - pct) snapped up, to the grid (5.6.4a)."""
    up, down = ref * (1 + PCT), ref * (1 - PCT)
    return floor(up / tick(up)) * tick(up), ceil(down / tick(down)) * tick(down)


# (a) a market buy at=open. Session 1: reference 10,000, open 13,000 at the upper limit.
U_A1, D_A1 = limits(10_000)
OPEN_A1, OPEN_A2 = 13_000, 13_100
assert OPEN_A1 >= U_A1 * (1 - TOL), "session 1: the open is near U, the buy is blocked"
# Session 2: reference 13,000, the previous close.
U_A2, D_A2 = limits(13_000)
assert OPEN_A2 < U_A2 * (1 - TOL), "session 2: the open buy fills at the open"

# (b) a market sell at=close of the 100 held. Session 1: reference 10,000, locked_down = true and
# close 7,000 = D: a close sell is blocked. Session 2: reference 7,000, not locked, close 7,200.
U_B1, D_B1 = limits(10_000)
CLOSE_B1, CLOSE_B2 = 7_000, 7_200
U_B2, D_B2 = limits(7_000)
assert CLOSE_B2 > D_B2, "session 2: the close sell fills at the close"

# (c) the other direction on (a)'s session 1: an at=open sell is blocked only when O <= D x
# (1 + tol); the open at the upper limit does not block it.
assert OPEN_A1 > D_A1 * (1 + TOL), "(c) the open sell fills at the open"

COLUMNS = ("part", "session", "up_limit", "down_limit", "event", "fill_qty", "fill_price",
           "remaining_qty")  # fmt: skip
ROWS = (
    {"part": "a", "session": 1, "up_limit": U_A1, "down_limit": D_A1,
     "event": "blocked(limit_up)", "fill_qty": 0, "fill_price": None, "remaining_qty": QTY},
    {"part": "a", "session": 2, "up_limit": U_A2, "down_limit": D_A2, "event": None,
     "fill_qty": QTY, "fill_price": OPEN_A2, "remaining_qty": 0},
    {"part": "b", "session": 1, "up_limit": U_B1, "down_limit": D_B1,
     "event": "blocked(limit_down)", "fill_qty": 0, "fill_price": None, "remaining_qty": QTY},
    {"part": "b", "session": 2, "up_limit": U_B2, "down_limit": D_B2, "event": None,
     "fill_qty": QTY, "fill_price": CLOSE_B2, "remaining_qty": 0},
    {"part": "c", "session": 1, "up_limit": U_A1, "down_limit": D_A1, "event": None,
     "fill_qty": QTY, "fill_price": OPEN_A1, "remaining_qty": 0},
)  # fmt: skip


def line(values: Any) -> str:
    return "{!s:<4} {!s:>7} {!s:>8} {!s:>10} {!s:<19} {!s:>8} {!s:>10} {!s:>13}".format(*values)


if __name__ == "__main__":
    print(line(COLUMNS))
    print("\n".join(map(line, map(itemgetter(*COLUMNS), ROWS))))
