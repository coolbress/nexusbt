"""G-54 by arithmetic only (spec 8.2, 5.6.3 (6)): the stale valuation price.

Run it: `uv run python tests/golden/check/G-54.py` prints one row per part. No loops, classes or
engine imports (`tests/golden/test_handcalc_self.py`). Exact fractions, so 100 x 0.9 is 90.
"""

from fractions import Fraction
from math import floor
from typing import Any

QTY, LAST_CLOSE = 10, 100  # held at t-1, and its last valid raw close

# (i) a 2:1 split at t, halted at t: the holding doubles, the stale price takes the factor 1/2.
i_qty = QTY * 2 // 1
i_mark = int(LAST_CLOSE * Fraction(1, 2))
i_value = i_qty * i_mark
i_bridge = i_value - QTY * LAST_CLOSE  # the day's NAV change with nothing else moving

# (ii) an ex-dividend date of 10 a share at t, halted at t: the price factor (100 - 10) / 100.
DIVIDEND = 10
ii_mark = int(LAST_CLOSE * Fraction(LAST_CLOSE - DIVIDEND, LAST_CLOSE))
ii_value = QTY * ii_mark
ii_receivable = QTY * DIVIDEND
assert ii_value + ii_receivable == QTY * LAST_CLOSE, "the dividend is not counted twice"

# (iv) the decision of (i)'s day: cash 1,000, target weight 0.5, sized on the same stale price.
CASH, WEIGHT = 1_000, Fraction(1, 2)
iv_value = CASH + i_qty * i_mark
iv_target = floor(WEIGHT * iv_value / i_mark)
iv_order = iv_target - i_qty

ROWS: tuple[dict[str, Any], ...] = (
    {"part": "i", "qty": i_qty, "mark": i_mark, "mark_status": "stale_adjusted",
     "holding_value": i_value, "receivable": 0, "total": i_value, "bridge_sum": i_bridge},
    {"part": "ii", "qty": QTY, "mark": ii_mark, "mark_status": "stale_adjusted",
     "holding_value": ii_value, "receivable": ii_receivable,
     "total": ii_value + ii_receivable, "bridge_sum": None},
    {"part": "iv", "decision_value": iv_value, "target_qty": iv_target, "order_qty": iv_order,
     "orders": min(abs(iv_order), 1)},
)  # fmt: skip

if __name__ == "__main__":
    print(*ROWS, sep="\n")
