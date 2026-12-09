"""G-79 by arithmetic only (spec 8.2, 5.5.1a): ERC with a diagonal covariance.

Run it: `uv run python tests/golden/check/G-79.py` prints, per name, the weight and its share of
the portfolio's variance. No loops, classes or engine imports
(`tests/golden/test_handcalc_self.py`). Exact fractions.
"""

from fractions import Fraction
from typing import Any

S_A, S_B, S_C = Fraction(1, 10), Fraction(1, 5), Fraction(2, 5)
TOTAL = 1 / S_A + 1 / S_B + 1 / S_C  # sum of 1/sigma: 10 + 5 + 5/2
W_A, W_B, W_C = (1 / S_A) / TOTAL, (1 / S_B) / TOTAL, (1 / S_C) / TOTAL
assert (Fraction(4, 7), Fraction(2, 7), Fraction(1, 7)) == (W_A, W_B, W_C)
# Correlation 0: the portfolio variance is the sum of w^2 sigma^2 and each name's share of it is
# its own term over that sum.
V_A, V_B, V_C = (W_A * S_A) ** 2, (W_B * S_B) ** 2, (W_C * S_C) ** 2
VAR = V_A + V_B + V_C
assert V_A == V_B == V_C  # w x sigma = 0.4/7 for each name


def row(instrument: str, weight: Fraction, variance: Fraction) -> dict[str, Any]:
    return {"instrument": instrument, "weight": round(float(weight), 6),
            "risk_share": round(float(variance / VAR), 6)}  # fmt: skip


ROWS = (row("A", W_A, V_A), row("B", W_B, V_B), row("C", W_C, V_C))

if __name__ == "__main__":
    print(*ROWS, sep="\n")
