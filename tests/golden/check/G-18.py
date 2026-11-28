"""G-18 by arithmetic only (spec 8.2, 5.6.10): new stock-dividend shares locked to the pay date.

Run it: `uv run python tests/golden/check/G-18.py` prints one row per session. No loops, classes
or engine imports (`tests/golden/test_handcalc_self.py`). Integers only.
"""

from datetime import date
from typing import Any

QTY, NUM, DEN = 100, 110, 100
EX, PAY = date(2020, 1, 6), date(2020, 1, 9)
qty = QTY * NUM // DEN  # 5.6.10: q' = (q x num) div den
assert QTY * NUM % DEN == 0, "no fractional share in this case"
new = qty - QTY  # the new shares, out of `sellable_qty` until the pay date


def row(day: date, close: int) -> dict[str, Any]:
    held = qty if day >= EX else QTY
    locked = new if EX <= day < PAY else 0
    return {"session": day.isoformat(), "qty": held, "sellable_qty": held - locked,
            "locked_qty": locked, "nav_minor": held * close}  # fmt: skip


ROWS = (
    row(date(2020, 1, 3), 11_000),
    row(date(2020, 1, 6), 10_000),
    row(date(2020, 1, 8), 10_000),
    row(date(2020, 1, 9), 10_000),
)

if __name__ == "__main__":
    print(*ROWS, sep="\n")
