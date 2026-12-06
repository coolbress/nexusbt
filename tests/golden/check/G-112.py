"""G-112 by arithmetic only (spec 8.2): a close at the limit when `locked_up` is absent.

Run it: `uv run python tests/golden/check/G-112.py` prints each order's outcome per part. No
loops, classes or engine imports (`tests/golden/test_handcalc_self.py`). Exact fractions.
"""

from fractions import Fraction
from operator import itemgetter
from typing import Any

REF = 10_000  # won, tradability_daily.reference_price in every session of the case
PCT = Fraction(30, 100)  # 8.2's pct for 2024 sessions
TOL = Fraction(5, 1000)  # [execution] kr_limit_tolerance, the default
QTY = 100  # shares, each order
# U and D on the 10-won grid (5,000 to 20,000 won): ref x 1.3 and ref x 0.7 need no snapping.
U, D = REF * (1 + PCT), REF * (1 - PCT)
assert U.denominator == 1, "U is a whole won"
assert D.denominator == 1, "D is a whole won"
assert int(U) % 10 == 0, "U is on the 10-won grid"
assert int(D) % 10 == 0, "D is on the 10-won grid"
OPEN_A, CLOSE_A = 12_000, 13_000  # (a): H 13,000, L 11,900
CLOSE_B = 12_990  # (b), the next session: one tick under U
OPEN_C, CLOSE_C = 7_500, 7_000  # (c): L 7,000

# No locked_up or locked_down column: a close at or beyond the limit blocks that side's close
# orders (5.6.5); an open buy is blocked only near U, O >= U x (1 - tol).
assert CLOSE_A >= U, "(a) the at=close buy is blocked(limit_up)"
assert OPEN_A < U * (1 - TOL), "(a) the at=open buy fills at the open"
assert U - CLOSE_B == 10, "(b) one tick under U: the close buy fills"
assert CLOSE_C <= D, "(c) the at=close sell is blocked(limit_down)"

COLUMNS = ("part", "order", "event", "fill_qty", "fill_price", "remaining_qty",
           "adds_to_limit_close_blocks")  # fmt: skip
ROWS: tuple[dict[str, Any], ...] = (
    {"part": "a", "order": "buy at=close", "event": "blocked(limit_up)", "fill_qty": 0,
     "fill_price": None, "remaining_qty": QTY, "adds_to_limit_close_blocks": 1},
    {"part": "a", "order": "buy at=open", "event": None, "fill_qty": QTY, "fill_price": OPEN_A,
     "remaining_qty": 0, "adds_to_limit_close_blocks": 0},
    {"part": "b", "order": "buy at=close", "event": None, "fill_qty": QTY,
     "fill_price": CLOSE_B, "remaining_qty": 0, "adds_to_limit_close_blocks": 0},
    {"part": "c", "order": "sell at=close", "event": "blocked(limit_down)", "fill_qty": 0,
     "fill_price": None, "remaining_qty": QTY, "adds_to_limit_close_blocks": 1},
)  # fmt: skip


def line(values: Any) -> str:
    return "{!s:<4} {!s:<13} {!s:<19} {!s:>8} {!s:>10} {!s:>13} {!s:>26}".format(*values)


if __name__ == "__main__":
    print(f"U {U}, D {D}, open threshold U x (1 - tol) = {float(U * (1 - TOL))}")
    print(line(COLUMNS))
    print("\n".join(map(line, map(itemgetter(*COLUMNS), ROWS))))
