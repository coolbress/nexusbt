"""G-122 by arithmetic only (spec 8.2, 5.6.10): share events with exact ratios.

Run it: `uv run python tests/golden/check/G-122.py` prints one line per value. No loops, classes
or engine imports (`tests/golden/test_handcalc_self.py`). Integers and exact fractions only.
"""

from fractions import Fraction
from typing import Any

# (a) 100 shares at 2.00, 1-for-10, 20.00 after; prices and cash in cents.
A_QTY, A_NUM, A_DEN, A_PREV, A_AFTER, A_CASH = 100, 1, 10, 200, 2_000, 113_333
a_qty = A_QTY * A_NUM // A_DEN
a_frac = Fraction(A_QTY * A_NUM % A_DEN, A_DEN)
a_lieu = round(a_frac * A_PREV / Fraction(A_NUM, A_DEN))
a_before = A_QTY * A_PREV + A_CASH
a_after = a_qty * A_AFTER + A_CASH + a_lieu

# (b) 90 shares at 0.40, 1-for-100: the fraction is paid at prev_close / rho, rounded once.
B_QTY, B_NUM, B_DEN, B_PREV = 90, 1, 100, 40
b_qty = B_QTY * B_NUM // B_DEN
b_frac = Fraction(B_QTY * B_NUM % B_DEN, B_DEN)
b_lieu = round(b_frac * B_PREV / Fraction(B_NUM, B_DEN))

# (c) a pending market buy of 9, lot 1, rebased by 1/100 at the start of its fill session.
C_REQUESTED, C_NUM, C_DEN = 9, 1, 100
c_requested = C_REQUESTED * C_NUM // C_DEN
c_remaining = C_REQUESTED * C_NUM // C_DEN  # nothing filled yet; lot 1
# 5.6.10: remaining' = 0 after the rebase dropped quantity ends CANCELLED, not FILLED.
assert c_remaining == 0 and c_requested < C_REQUESTED
c_status = "CANCELLED"


def row(part: str, metric: str, value: Any) -> dict[str, Any]:
    return {"part": part, "metric": metric, "value": value}


ROWS = (
    row("a", "qty_after", a_qty),
    row("a", "cash_in_lieu_minor", a_lieu),
    row("a", "nav_before_minor", a_before),
    row("a", "nav_after_minor", a_after),
    row("b", "qty_after", b_qty),
    row("b", "fraction", float(b_frac)),
    row("b", "cash_in_lieu_minor", b_lieu),
    row("c", "remaining_qty", c_remaining),
    row("c", "status", c_status),
    row("c", "status_not", "FILLED"),
    row("c", "open_fills", min(c_remaining, 1)),
)

if __name__ == "__main__":
    print(*map("{0[part]} {0[metric]:<19} {0[value]}".format, ROWS), sep="\n")
