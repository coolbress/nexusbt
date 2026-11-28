"""G-120 by arithmetic only (spec 8.2): the cash of the thin backtest.

Run it: `uv run python tests/golden/check/G-120.py` prints one line per value. No loops, classes
or engine imports (`tests/golden/test_handcalc_self.py`). Exact fractions and decimals, so no
float product loses a share or a won.
"""

from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from math import floor
from typing import Any

# (a) cash 0; sell 100 at 50.00 and buy 90 at 50.00 at the same open, in cents. Sells first.
A_OPEN = 5_000
a_after_sell = 0 + 100 * A_OPEN
a_k = min(Fraction(1), Fraction(a_after_sell, 90 * A_OPEN))
a_fill = floor(a_k * 90)
a_cash = a_after_sell - a_fill * A_OPEN

# (b) 1,000,000 won, ten targets of 0.10 sized on a close of 1,000, every open 1,050.
B_CASH, B_NAMES, B_CLOSE, B_OPEN = 1_000_000, 10, 1_000, 1_050
b_target = floor(Fraction(1, 10) * B_CASH / B_CLOSE)
b_need = B_NAMES * b_target * B_OPEN
b_k = min(Fraction(1), Fraction(B_CASH, b_need))
assert b_k < 1, "G-120 (b) is a shortfall"
b_fill = floor(b_k * b_target)
b_spend = B_NAMES * b_fill * B_OPEN
assert b_spend <= B_CASH, "step (2) of the allocation takes no share off"

# (c) a dividend of 0.4 won a share on 3 shares: one entry, rounded once, half-up.
ONE = Decimal(1)
c_unrounded = 3 * Decimal("0.4")
c_amount = int(c_unrounded.quantize(ONE, rounding=ROUND_HALF_UP))
c_per_share = 3 * int(Decimal("0.4").quantize(ONE, rounding=ROUND_HALF_UP))  # wrong

# (d) a receivable of 5,000.00 becomes cash at the start of t; prices do not move. In cents.
D_CASH, D_HOLDING, D_RECEIVABLE = 1_000_000, 100 * 5_000, 500_000
d_before = D_CASH + D_HOLDING + D_RECEIVABLE
d_cash = D_CASH + D_RECEIVABLE
d_after = d_cash + D_HOLDING + 0
assert d_after == d_before

# (e) a pay date on Saturday 2016-02-20: paid at the start of the first session on or after it.
EX, PAY, AMOUNT = date(2016, 2, 16), date(2016, 2, 20), 100_000
assert PAY.weekday() == 5, "a Saturday"
e_paid = PAY + timedelta(days=7 - PAY.weekday())  # the Monday after
e_last_close = PAY - timedelta(days=1)  # Friday, the last session before the pay date
assert (e_paid.weekday(), e_last_close.weekday()) == (0, 4)


def row(part: str, metric: str, value: Any) -> dict[str, Any]:
    return {"part": part, "metric": metric, "value": value}


ROWS = (
    row("a", "cash_after_sell_minor", a_after_sell),
    row("a", "buy_fill_qty", a_fill),
    row("a", "buy_cancelled_qty", 90 - a_fill),
    row("a", "cash_after_minor", a_cash),
    row("b", "order_qty_each", b_target),
    row("b", "need_minor", b_need),
    row("b", "fill_qty_each", b_fill),
    row("b", "cancelled_qty_each", b_target - b_fill),
    row("b", "cancel_reason", "insufficient_cash"),
    row("b", "spend_minor", b_spend),
    row("b", "cash_after_minor", B_CASH - b_spend),
    row("c", "entries", 1),
    row("c", "amount_unrounded", float(c_unrounded)),
    row("c", "amount_minor", c_amount),
    row("c", "per_share_rounding_wrong", c_per_share),
    row("d", "nav_before_minor", d_before),
    row("d", "cash_at_t_minor", d_cash),
    row("d", "receivable_at_t_minor", 0),
    row("d", "nav_at_t_minor", d_after),
    row("e", "paid_at_start_of", e_paid.isoformat()),
    row("e", "receivable_from", EX.isoformat()),
    row("e", "receivable_last_close", e_last_close.isoformat()),
    row("e", "receivable_minor_until_paid", AMOUNT),
    row("e", "cash_change_minor", AMOUNT),
)

if __name__ == "__main__":
    print(*map("{0[part]} {0[metric]:<28} {0[value]}".format, ROWS), sep="\n")
