"""G-124 by arithmetic only (spec 8.2, 5.7): ratios under one year, the zero-variance bound.

Run it: `uv run python tests/golden/check/G-124.py` prints one line per row. No loops, classes
or engine imports (`tests/golden/test_handcalc_self.py`). Part (b) is in exact fractions until
the last step: the excess returns are differences near 1e-10 of numbers near 1e-4.
"""

from datetime import date
from fractions import Fraction
from math import floor, sqrt
from typing import Any

ANNUAL = 252
# (a) 60 sessions over 87 calendar days, sample standard deviation of the daily returns 1%.
A_SESSIONS, A_DAYS, A_STD = 60, 87, 0.01
assert A_DAYS < 365
a_label = f"under one year: {A_SESSIONS} sessions"

# (b) cash only: 100,000,000 won, 350 bp a year, day count 365, interest half-up to the won.
CASH_0, RATE, DAY_COUNT = 100_000_000, Fraction(350, 10_000), 365
S0, S1, S2, S3, S4, S5 = (date(2024, 1, 8), date(2024, 1, 9), date(2024, 1, 10),
                          date(2024, 1, 11), date(2024, 1, 12), date(2024, 1, 15))  # fmt: skip


def interest(cash: int, days: int) -> int:
    """5.6.3 (1)(0): cash x rate x days / day_count, half-up to the minor unit."""
    return floor(cash * RATE * days / DAY_COUNT + Fraction(1, 2))


def excess(cash: int, days: int) -> Fraction:
    """r_t - rf_t: the booked interest over the cash before, less the unrounded daily rate."""
    return Fraction(interest(cash, days), cash) - RATE * days / DAY_COUNT


def sig3(x: float) -> float:
    return float(f"{x:.2e}")


d1, d2, d3, d4, d5 = ((S1 - S0).days, (S2 - S1).days, (S3 - S2).days, (S4 - S3).days,
                      (S5 - S4).days)  # fmt: skip
c1 = CASH_0 + interest(CASH_0, d1)
c2 = c1 + interest(c1, d2)
c3 = c2 + interest(c2, d3)
c4 = c3 + interest(c3, d4)
c5 = c4 + interest(c4, d5)
e1, e2, e3, e4, e5 = (excess(CASH_0, d1), excess(c1, d2), excess(c2, d3), excess(c3, d4),
                      excess(c4, d5))  # fmt: skip
T = 5
mean = (e1 + e2 + e3 + e4 + e5) / T
std = sqrt(((e1 - mean) ** 2 + (e2 - mean) ** 2 + (e3 - mean) ** 2 + (e4 - mean) ** 2
            + (e5 - mean) ** 2) / (T - 1))  # fmt: skip
# 5.7 Sharpe: eps = (half a minor unit / the lowest NAV before a return) x sqrt(T / (T - 1)).
epsilon = Fraction(1, 2) / min(CASH_0, c1, c2, c3, c4) * sqrt(T / (T - 1))
sharpe: Any = "n/a (zero variance)" if std <= epsilon else float(mean) / std * sqrt(ANNUAL)


def accrual(day: date, days: int, before: int, after: int, e: Fraction) -> dict[str, Any]:
    return {"part": "b", "session": day.isoformat(), "days": days,
            "interest_minor": after - before, "cash_minor": after,
            "excess_return": sig3(float(e))}  # fmt: skip


ROWS = (
    {"part": "a", "metric": "volatility", "value": round(A_STD * sqrt(ANNUAL), 6)},
    {"part": "a", "metric": "volatility_label", "value": a_label},
    {"part": "a", "metric": "sharpe_label", "value": a_label},
    accrual(S1, d1, CASH_0, c1, e1),
    accrual(S2, d2, c1, c2, e2),
    accrual(S3, d3, c2, c3, e3),
    accrual(S4, d4, c3, c4, e4),
    accrual(S5, d5, c4, c5, e5),
    {"part": "b", "metric": "excess_std", "value": sig3(std)},
    {"part": "b", "metric": "epsilon", "value": sig3(epsilon)},
    {"part": "b", "metric": "sharpe", "value": sharpe},
    {"part": "b", "metric": "plain_ratio_not_printed",
     "value": round(float(mean) / std * sqrt(ANNUAL), 2)},
)  # fmt: skip

if __name__ == "__main__":
    print(*ROWS, sep="\n")
