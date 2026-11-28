"""G-17 by arithmetic only (spec 8.2, 5.6.10): a 1:10 reverse split, fractional-share cash.

Run it: `uv run python tests/golden/check/G-17.py` prints one row per session and phase. No
loops, classes or engine imports (`tests/golden/test_handcalc_self.py`). Integers and exact
fractions only.
"""

from fractions import Fraction
from typing import Any

QTY, AVG_COST, CASH = 105, 900, 50_000  # at the 2020-01-02 close; won, minor unit 1
NUM, DEN = 1, 10
RHO = Fraction(NUM, DEN)
CLOSE_0102, CLOSE_0103 = 1_000, 10_000

nav_0102 = QTY * CLOSE_0102 + CASH
# 2020-01-03 session_start (5.6.10): q' = (q x num) div den, the rest of it paid in cash at
# prev_close_raw / rho, rounded once to the minor unit; avg_cost' = avg_cost / rho.
qty = QTY * NUM // DEN
frac = Fraction(QTY * NUM % DEN, DEN)
in_lieu = round(frac * CLOSE_0102 / RHO)
cash = CASH + in_lieu
avg_cost = int(AVG_COST / RHO)
nav_0103 = qty * CLOSE_0103 + cash
assert nav_0103 == nav_0102, "the split moves no value"

NONE: dict[str, Any] = {"cash_in_lieu_minor": None, "nav_minor": None}
ROWS = (
    NONE | {"session": "2020-01-02", "phase": "close_mark", "qty": QTY, "avg_cost": AVG_COST,
            "cash_minor": CASH, "nav_minor": nav_0102},
    NONE | {"session": "2020-01-03", "phase": "session_start", "qty": qty, "avg_cost": avg_cost,
            "cash_in_lieu_minor": in_lieu, "cash_minor": cash},
    NONE | {"session": "2020-01-03", "phase": "close_mark", "qty": qty, "avg_cost": avg_cost,
            "cash_minor": cash, "nav_minor": nav_0103},
)  # fmt: skip

if __name__ == "__main__":
    print(*ROWS, sep="\n")
