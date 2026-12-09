"""G-78 by arithmetic only (spec 8.2, 5.5.1a): inverse volatility weights.

Run it: `uv run python tests/golden/check/G-78.py` prints, per form and name, the weight. No
loops, classes or engine imports (`tests/golden/test_handcalc_self.py`). Exact fractions.
"""

from fractions import Fraction
from typing import Any

SIGMA_A, SIGMA_B = Fraction(1, 10), Fraction(1, 5)
U_A, U_B = 1 / SIGMA_A, 1 / SIGMA_B  # u_i = 1 / sigma_i (5.5.1a)
W_A, W_B = U_A / (U_A + U_B), U_B / (U_A + U_B)
# The same weights without dividing by sigma: the other name's sigma over the sum.
assert W_A == SIGMA_B / (SIGMA_A + SIGMA_B)
assert W_B == SIGMA_A / (SIGMA_A + SIGMA_B)
TOP = 'top(2, weight="inverse_vol")'
SIZING = "sizing=nx.size.inverse_vol()"


def row(form: str, instrument: str, weight: Fraction) -> dict[str, Any]:
    return {"form": form, "instrument": instrument, "weight": round(float(weight), 6)}


# Both forms read the one sigma (3.7), so each name gets the same fraction in both.
ROWS = (row(TOP, "A", W_A), row(TOP, "B", W_B), row(SIZING, "A", W_A), row(SIZING, "B", W_B))

if __name__ == "__main__":
    print(*ROWS, sep="\n")
