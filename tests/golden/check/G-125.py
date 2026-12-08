"""G-125 by arithmetic only (spec 8.2, 5.7): Sortino with no downside.

Run it: `uv run python tests/golden/check/G-125.py` prints "n/a (no downside)" for (a) and
15.874508 for (b). No loops, classes or engine imports (`tests/golden/test_handcalc_self.py`).
"""

from math import sqrt
from typing import Any

ANNUAL = 252  # 5.7: the one annualisation of volatility, Sharpe and Sortino

# (a) 0.01, 0.00, 0.02: the squared shortfalls are all 0.
A1, A2, A3 = 0.01, 0.00, 0.02
a_downside = sqrt((min(A1, 0) ** 2 + min(A2, 0) ** 2 + min(A3, 0) ** 2) / 3)
a_sortino = "n/a (no downside)" if a_downside == 0 else "a number"

# (b) the same with -0.01 added: target 0, rf not subtracted, divided by all four.
B1, B2, B3, B4 = 0.01, 0.00, 0.02, -0.01
b_mean = (B1 + B2 + B3 + B4) / 4
b_downside = sqrt((min(B1, 0) ** 2 + min(B2, 0) ** 2 + min(B3, 0) ** 2 + min(B4, 0) ** 2) / 4)
b_sortino = b_mean / b_downside * sqrt(ANNUAL)
# Averaged over the one negative return alone, the denominator would be 0.01, not 0.005.
assert round(b_downside, 6) != round(sqrt(min(B4, 0) ** 2 / 1), 6)


def row(part: str, metric: str, value: Any) -> dict[str, Any]:
    return {"part": part, "metric": metric, "value": value}


ROWS = (
    row("a", "sortino", a_sortino),
    row("b", "mean", round(b_mean, 6)),
    row("b", "downside_deviation", round(b_downside, 6)),
    row("b", "sortino", round(b_sortino, 6)),
    row("b", "label", f"under one year: {len((B1, B2, B3, B4))} sessions"),
)

if __name__ == "__main__":
    print(*map("{0[part]} {0[metric]:<18} {0[value]}".format, ROWS), sep="\n")
