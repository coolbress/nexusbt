"""G-30 by arithmetic only (spec 8.2, 5.6.14): what is left when the run ends.

Run it: `uv run python tests/golden/check/G-30.py` prints one line per value. No loops, classes
or engine imports (`tests/golden/test_handcalc_self.py`). Exact fractions, won.
"""

from fractions import Fraction
from math import floor
from typing import Any

QTY, CASH, PER_SHARE, LAST_CLOSE = 100, 0, 500, 9_500
receivable = QTY * PER_SHARE  # ex before the last session, pay date after it: unpaid
value = CASH + QTY * LAST_CLOSE + receivable  # decision_value at the last close
target = floor(Fraction(1, 2) * value / LAST_CLOSE)
delta = target - QTY  # below 0: a sell, due at the open after the last session
assert delta < 0


def row(metric: str, v: Any) -> dict[str, Any]:
    return {"metric": metric, "value": v}


ROWS = (
    row("final_qty", QTY),  # no forced liquidation
    row("final_cash_minor", CASH),
    row("final_nav_minor", value),
    row("final_open_orders", 1),
    row("open_order_side", "sell"),
    row("open_order_remaining_qty", -delta),
    row("unpaid_receivables_minor", receivable),
    row("forced_liquidation_fills", 0),
)

if __name__ == "__main__":
    print(*map("{0[metric]:<25} {0[value]}".format, ROWS), sep="\n")
