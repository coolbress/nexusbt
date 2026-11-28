"""G-121 by arithmetic only (spec 8.2, 5.6.13): a delisting with `ret_observed`.

Run it: `uv run python tests/golden/check/G-121.py` prints one row per part and moment. No
loops, classes or engine imports (`tests/golden/test_handcalc_self.py`). Integers and exact
fractions, amounts in cents.
"""

from fractions import Fraction
from math import isnan
from typing import Any

# (a) 100 shares, ref_price = Thursday's close 50.00, ret_observed 0, no distribution.
A_QTY, A_REF = 100, 5_000
a_mark = A_QTY * A_REF
a_terminal = int(A_QTY * A_REF * (1 + Fraction(0)))  # 5.6.13 (b): q x ref_units x (1 + r)
assert a_terminal == a_mark, "the removal moves no NAV"

# (b) 5,000.00 paid at the start of the third session after x; a buy of 80 at 50.00 at its open.
B_TERMINAL, B_QTY, B_OPEN = 500_000, 80, 5_000
b_cash = 0 + B_TERMINAL
assert b_cash >= B_QTY * B_OPEN, "the cash is there before the open, so nothing is cancelled"
b_after = b_cash - B_QTY * B_OPEN

# (c) one share each of A, B and C at 100.00; C: last close 100.00, then r = -0.5 at x (day 6).
C_CLOSE = 10_000
c_held = 3 * C_CLOSE  # C at its last valid close on days 4 and 5
c_terminal = int(1 * C_CLOSE * (1 + Fraction(-1, 2)))
c_after = 2 * C_CLOSE + c_terminal


def nav(part: str, moment: str, value: int) -> dict[str, Any]:
    return {"part": part, "moment": f"{moment} close_mark", "nav_minor": value,
            "nav_is_nan": isnan(value)}  # fmt: skip


ROWS: tuple[dict[str, Any], ...] = (
    {"part": "a", "moment": "2024-03-07 close_mark", "qty": A_QTY, "holding_value_minor": a_mark,
     "receivable_minor": 0, "fills": 0, "nav_minor": a_mark},
    {"part": "a", "moment": "2024-03-08 close_mark", "qty": 0, "holding_value_minor": 0,
     "receivable_minor": None, "fills": 0, "nav_minor": a_terminal},  # its form on x: open
    {"part": "b", "moment": "2024-03-13 session_start", "cash_minor": b_cash, "receivable_minor": 0,
     "buy_fill_qty": None},
    {"part": "b", "moment": "2024-03-13 open", "cash_minor": b_after, "receivable_minor": 0,
     "buy_fill_qty": B_QTY},
    nav("c", "day 3", 3 * C_CLOSE),
    nav("c", "day 4", c_held),  # the first stale mark: no bar from day 4
    nav("c", "day 5", c_held),
    nav("c", "day 6", c_after),
    {"part": "c", "moment": "end of run", "run_completed": True},  # 8.2's statement
)  # fmt: skip

if __name__ == "__main__":
    print(*ROWS, sep="\n")
