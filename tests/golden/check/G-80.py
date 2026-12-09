"""G-80 by arithmetic only (spec 8.2, 5.5.1a): ERC with a correlated pair, and its fallback.

Run it: `uv run python tests/golden/check/G-80.py` prints, per name, the weight and its risk
share, then the fallback of (b). No loops, classes or engine imports
(`tests/golden/test_handcalc_self.py`); the square root is the only function beyond
arithmetic.
"""

from math import sqrt
from typing import Any

SIGMA = 0.1  # every name's volatility
# (a) A and B move as one name, so the variance is (2a s)^2 + (c s)^2. Equal risk
# contributions need 2a^2 = c^2, with 2a + c = 1.
C_OVER_A = sqrt(2)  # c = sqrt2 x a
A = 1 / (2 + C_OVER_A)
C = 1 - 2 * A
assert abs(C - C_OVER_A * A) < 1e-15
# Sigma w for A is s^2 (a + a) (correlation 1 with B, 0 with C); for C it is s^2 c.
VAR = 2 * A * (SIGMA**2 * 2 * A) + C * (SIGMA**2 * C)
RC_A = A * (SIGMA**2 * 2 * A) / VAR
RC_C = C * (SIGMA**2 * C) / VAR
# (b) 150 valid rows of a 252 window against 0.8 x 252: fallback (c) to inverse_vol.
NEEDED, VALID = 0.8 * 252, 150
assert VALID < NEEDED
EQUAL = 1 / 3  # equal sigma, so 1/sigma is the same for the three names
FALLBACK_NOTICE = "E43 x1 erc_fallback:c"


def row(part: str, instrument: str, weight: Any, share: Any) -> dict[str, Any]:
    return {"part": part, "instrument": instrument, "weight": weight, "risk_share": share}


ROWS = (
    row("a", "A", round(A, 6), round(RC_A, 6)),
    row("a", "B", round(A, 6), round(RC_A, 6)),
    row("a", "C", round(C, 6), round(RC_C, 6)),
    row("b", "all", round(EQUAL, 6), None),
    row("b", "notice", None, FALLBACK_NOTICE),
)

if __name__ == "__main__":
    print(*ROWS, sep="\n")
