"""G-48 by arithmetic only (spec 8.2, 5.6.9): a valuation gain without trades.

Run it: `uv run python tests/golden/check/G-48.py` prints the day's bridge row. No loops, classes
or engine imports (`tests/golden/test_handcalc_self.py`). Integers only, won.
"""

from typing import Any

QTY, CASH, CLOSE_0102, CLOSE_0103 = 100, 5_000, 10_000, 10_100
nav_before = QTY * CLOSE_0102 + CASH
nav = QTY * CLOSE_0103 + CASH
price_pnl = QTY * (CLOSE_0103 - CLOSE_0102)  # holding x the change in its valuation price
QUIET = {"distributions": 0, "action_corrections": 0, "costs": 0, "financing": 0,
         "external_flows": 0, "rounding": 0}  # fmt: skip
bridge = (price_pnl + QUIET["distributions"] + QUIET["action_corrections"] + QUIET["costs"]
          + QUIET["financing"] + QUIET["external_flows"] + QUIET["rounding"])  # fmt: skip

ROWS: tuple[dict[str, Any], ...] = (
    {"session": "2020-01-03", "nav_before_minor": nav_before, "nav_minor": nav,
     "price_pnl": price_pnl} | QUIET
    | {"bridge_sum": bridge, "bridge_minus_nav_change": bridge - (nav - nav_before)},
)  # fmt: skip

if __name__ == "__main__":
    print(*ROWS, sep="\n")
