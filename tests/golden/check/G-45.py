"""G-45 by arithmetic only (spec 8.2, 5.3.3a): a split ratio amended before it takes effect.

Run it: `uv run python tests/golden/check/G-45.py` prints one row per session and phase. No
loops, classes or engine imports (`tests/golden/test_handcalc_self.py`). Exact fractions, won.
"""

from fractions import Fraction
from math import floor
from typing import Any

QTY, CASH, CLOSE_0103, OPEN_0106, CLOSE_0106 = 100, 3_000_000, 30_000, 10_000, 10_000
FIRST, AMENDED = (2, 1), (3, 1)  # the two versions' ratio_num / ratio_den

# 2020-01-03 decision: the order is sized on that close, before the split.
value = CASH + QTY * CLOSE_0103
order = floor(Fraction(65, 100) * value / CLOSE_0103) - QTY
# 2020-01-06 session_start: the version with the later ts_known, the amended one (5.3.3a (2)).
num, den = AMENDED
qty = QTY * num // den
requested = order * num // den
remaining = order * num // den  # nothing filled yet; lot 1
assert requested - 0 - remaining == 0  # cancelled' (5.6.10), INV-18
# 2020-01-06 open and close_mark.
assert remaining * OPEN_0106 <= CASH
cash = CASH - remaining * OPEN_0106
nav = (qty + remaining) * CLOSE_0106 + cash
assert nav == value, "the split and the fill at the split price move no value"

COLUMNS = ("session", "phase", "qty", "order_requested_qty", "order_remaining_qty", "fill_qty",
           "cash_minor", "value_minor")  # fmt: skip
NONE: dict[str, Any] = dict.fromkeys(COLUMNS)
ROWS: tuple[dict[str, Any], ...] = (
    NONE | {"session": "2020-01-03", "phase": "decision", "qty": QTY,
            "order_requested_qty": order, "order_remaining_qty": order, "cash_minor": CASH,
            "value_minor": value},
    NONE | {"session": "2020-01-06", "phase": "session_start", "qty": qty,
            "order_requested_qty": requested, "order_remaining_qty": remaining,
            "cash_minor": CASH},
    NONE | {"session": "2020-01-06", "phase": "open", "qty": qty + remaining,
            "order_requested_qty": requested, "order_remaining_qty": 0, "fill_qty": remaining,
            "cash_minor": cash},
    NONE | {"session": "2020-01-06", "phase": "close_mark", "qty": qty + remaining,
            "order_requested_qty": requested, "order_remaining_qty": 0, "cash_minor": cash,
            "value_minor": nav},
    {"metric": "qty_by_first_version_wrong", "value": QTY * FIRST[0] // FIRST[1]},
    {"metric": "order_by_first_version_wrong", "value": order * FIRST[0] // FIRST[1]},
)  # fmt: skip

if __name__ == "__main__":
    print(*ROWS, sep="\n")
