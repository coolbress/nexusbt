"""G-53 by arithmetic only (spec 8.2, 5.6.1): integer share arithmetic.

Run it: `uv run python tests/golden/check/G-53.py` prints one line per part and policy. No
loops, classes or engine imports (`tests/golden/test_handcalc_self.py`). The `wrong` numbers are
computed in floats on purpose: they are what this rule exists to avoid.
"""

from decimal import Decimal
from fractions import Fraction
from math import floor
from typing import Any

E13, E30 = "E13", "E30 ratio_decimal_literal"
BLANK: dict[str, Any] = dict.fromkeys(
    ("policy", "ratio", "shares", "fraction", "cash_in_lieu_minor", "outcome", "wrong")
)


def applied(part: str, qty: int, ratio: Fraction, **more: Any) -> dict[str, Any]:
    """5.6.1 (3): q' = (q x num) div den, the fraction ((q x num) mod den) / den."""
    product = qty * ratio.numerator
    return BLANK | {"part": part, "ratio": f"{ratio.numerator}/{ratio.denominator}",
                    "shares": product // ratio.denominator,
                    "fraction": round(float(Fraction(product % ratio.denominator,
                                                     ratio.denominator)), 6)} | more  # fmt: skip


def literal(share_factor: str) -> Fraction:
    """`decimal_ratio = "literal"`: the decimal as written is the exact fraction, reduced."""
    return Fraction(Decimal(share_factor))


def floor_shares(x: float) -> int:
    """5.6.1 (2): a float within 1e-6 of a whole number is that number, otherwise floored."""
    return round(x) if abs(x - round(x)) <= 1e-6 else floor(x)


UNPRICED = "no price given"  # a fraction paid in cash where 8.2 gives no previous close
# (c) 8.2 names 128, not the formula; one float form that gives it: 100 + floor(100 x 0.29).
c_wrong = 100 + floor(100 * 0.29)
# (d) the target share count, and what floor alone gives for the same float.
d_float = 0.57 * 100_000 / 1_000
# (f) the fraction of a share in cash at prev_close_raw / rho, rounded once (5.6.10).
f_lieu = round(Fraction(7 % 3, 3) * 1_000 / Fraction(1, 3))
# (k) the exact ratio and the f64 column disagree by more than 1e-12, relative.
assert abs(Fraction("0.2") - Fraction(1, 8)) / Fraction(1, 8) > Fraction(1, 10**12)

ROWS = (
    applied("a", 16, Fraction(1, 8)),
    applied("b", 300, Fraction(1, 3)),
    applied("c", 100, Fraction(129, 100), wrong=c_wrong),
    BLANK | {"part": "d", "shares": floor_shares(d_float), "wrong": floor(d_float)},
    BLANK | {"part": "e", "policy": "require_exact", "outcome": E13},
    applied("f", 7, Fraction(1, 3), cash_in_lieu_minor=f_lieu),
    applied("g", 16, literal("0.125"), policy="literal", outcome=E30),
    applied("h", 300, literal("0.333"), policy="literal", outcome=E30,
            cash_in_lieu_minor=UNPRICED),
    applied("i", 30_000, Fraction(3333, 10_000), wrong=30_000 * 1 // 3),
    BLANK | {"part": "j", "outcome": E13},
    BLANK | {"part": "k", "policy": "exclude_instrument",
             "outcome": "excluded ca_ratio_disagrees"},
    BLANK | {"part": "k", "policy": "require_exact", "outcome": E13},
    applied("k", 16, literal("0.2"), policy="literal", outcome=E30,
            cash_in_lieu_minor=UNPRICED),
)  # fmt: skip

if __name__ == "__main__":
    print(*ROWS, sep="\n")
