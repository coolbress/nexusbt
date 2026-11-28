"""G-15 by arithmetic only (spec 8.2, 5.6.3 (7)): a new decision replaces a pending order.

Run it: `uv run python tests/golden/check/G-15.py` prints one row per session, phase and order.
No loops, classes or engine imports (`tests/golden/test_handcalc_self.py`). Exact fractions.
"""

from fractions import Fraction
from math import floor
from typing import Any

CAPITAL = 10_000_000  # won; zero costs
CLOSE_0102, OPEN_0106, CLOSE_0106 = 10_000, 10_000, 10_100
STALE_0103 = CLOSE_0102  # halted on 01-03: the last valid raw close, no event since

# 2020-01-02 decision: order 1. 2020-01-03: halted, so nothing fills and the cash is whole.
first = floor(Fraction(5, 10) * CAPITAL / CLOSE_0102)
blocked_fill = 0
# 2020-01-03 decision: V is still the cash; order 2 for the new target, order 1 replaced.
value_0103 = CAPITAL - blocked_fill * CLOSE_0102
second = floor(Fraction(3, 10) * value_0103 / STALE_0103) - blocked_fill
# 2020-01-06: only order 2 fills.
cash = CAPITAL - second * OPEN_0106
nav = second * CLOSE_0106 + cash

COLUMNS = ("session", "phase", "order", "order_qty", "fill_qty", "status", "reason",
           "cash_minor", "qty", "value_minor")  # fmt: skip
NONE: dict[str, Any] = dict.fromkeys(COLUMNS)
D0, D1, D2 = "2020-01-02", "2020-01-03", "2020-01-06"
ROWS = (
    NONE | {"session": D0, "phase": "decision", "order": 1, "order_qty": first, "status": "NEW"},
    NONE | {"session": D0, "phase": "decision", "cash_minor": CAPITAL, "qty": 0,
            "value_minor": CAPITAL},
    NONE | {"session": D1, "phase": "open", "order": 1, "fill_qty": blocked_fill,
            "status": "ACCEPTED"},  # halted: no fill; the session's one reason is `replaced`
    NONE | {"session": D1, "phase": "decision", "order": 1, "status": "CANCELLED",
            "reason": "replaced"},
    NONE | {"session": D1, "phase": "decision", "order": 2, "order_qty": second, "status": "NEW"},
    NONE | {"session": D1, "phase": "decision", "cash_minor": CAPITAL, "qty": blocked_fill,
            "value_minor": value_0103},
    NONE | {"session": D2, "phase": "open", "order": 2, "fill_qty": second, "status": "FILLED"},
    NONE | {"session": D2, "phase": "open", "cash_minor": cash, "qty": second},
    NONE | {"session": D2, "phase": "close_mark", "cash_minor": cash, "qty": second,
            "value_minor": nav},
)  # fmt: skip

if __name__ == "__main__":
    print(*ROWS, sep="\n")
