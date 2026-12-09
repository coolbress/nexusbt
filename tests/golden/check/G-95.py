"""G-95 by arithmetic only (spec 8.2, 5.5.1a): hand-calculated sizers.

Run it: `uv run python tests/golden/check/G-95.py` prints, per name, the unscaled value, the
factor applied and the weight, for `size.score` (rank and raw), `size.vol_parity`, and
`size.equal` followed by `cash_floor`. No loops, classes or engine imports
(`tests/golden/test_handcalc_self.py`). Exact fractions.
"""

from fractions import Fraction
from typing import Any

F = Fraction


def six(x: Fraction | None) -> float | None:
    return None if x is None else round(float(x), 6)


def row(
    part: str, name: str, raw: Fraction | None, scale: Fraction | None, weight: Fraction | None
) -> dict[str, Any]:
    return {"part": part, "instrument": name, "raw": None if raw is None else _num(raw),
            "scale": six(scale), "weight": six(weight)}  # fmt: skip


def _num(x: Fraction) -> int | float:
    """A whole number as an int, anything else rounded to 6 decimals (the yaml's `raw`)."""
    return int(x) if x.denominator == 1 else round(float(x), 6)


# (a) rank: u = n + 1 - rank, n = 3, ranks 1, 2, 3; weights u / sum u.
UA = (F(3 + 1 - 1), F(3 + 1 - 2), F(3 + 1 - 3))
SA = UA[0] + UA[1] + UA[2]
# (b) raw: u = max(s, 0) for scores 2, 1, -1 on the long side; the third is 0, not skipped.
UB = (max(F(2), F(0)), max(F(1), F(0)), max(F(-1), F(0)))
SB = UB[0] + UB[1] + UB[2]
SKIPS_B = 0  # a u of 0 is a weight of 0; only "all u are 0" falls back to equal + skips (5.5.1a)
# (c) vol_parity: w = (target / n) / sigma; multiplied by 1 / sum w when the sum is over 1.
HALF = F(15, 100) / 2  # target 0.15 over n = 2 names


def parity(sigma_a: Fraction, sigma_b: Fraction) -> tuple[Fraction, Fraction, Fraction]:
    """The two raw weights and the factor 1 / sum when it applies (1 otherwise)."""
    wa, wb = HALF / sigma_a, HALF / sigma_b
    return wa, wb, (1 / (wa + wb) if wa + wb > 1 else F(1))


C1A, C1B, K1 = parity(F(5, 100), F(30, 100))  # sigma 0.05 and 0.30
C2A, C2B, K2 = parity(F(10, 100), F(30, 100))  # sigma 0.10 and 0.30
# (d) equal 0.5, 0.5; cash_floor(c): multiplied by (1 - c) / sum |w| when the sum is over 1 - c.
FLOOR = F(1, 10)
SUM_D = F(1, 2) + F(1, 2)
KD = (1 - FLOOR) / SUM_D if SUM_D > 1 - FLOOR else F(1)

ROWS = (
    row("a", "A", UA[0], None, UA[0] / SA), row("a", "B", UA[1], None, UA[1] / SA),
    row("a", "C", UA[2], None, UA[2] / SA),
    row("b", "A", UB[0], None, UB[0] / SB), row("b", "B", UB[1], None, UB[1] / SB),
    row("b", "C", UB[2], None, UB[2] / SB),
    {"part": "b", "instrument": "skips_rows", "raw": SKIPS_B, "scale": None, "weight": None},
    row("c1", "A", C1A, K1, C1A * K1), row("c1", "B", C1B, K1, C1B * K1),
    row("c2", "A", C2A, K2, C2A * K2), row("c2", "B", C2B, K2, C2B * K2),
    row("d", "A", F(1, 2), KD, F(1, 2) * KD), row("d", "B", F(1, 2), KD, F(1, 2) * KD),
    row("d", "cash", None, None, 1 - SUM_D * KD),
)  # fmt: skip

if __name__ == "__main__":
    print(*ROWS, sep="\n")
