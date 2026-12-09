"""G-85 by arithmetic only (spec 8.2, 5.5.2): the `regime` rule.

Run it: `uv run python tests/golden/check/G-85.py` prints, per part, the multiplier, the weight of
each of the four names and the cash. No loops, classes or engine imports
(`tests/golden/test_handcalc_self.py`). Exact fractions.
"""

from fractions import Fraction
from typing import Any

OFF = Fraction(3, 10)
W = Fraction(1, 4)  # each of the four names before the rule
N = 4


def part(name: str, m: Fraction) -> dict[str, Any]:
    """One decision: w x m for each name, the rest is cash (no redistribution, 5.5.2)."""
    return {"part": name, "m": round(float(m), 6), "weight_each": round(float(W * m), 6),
            "cash": round(float(1 - N * W * m), 6)}  # fmt: skip


# (a) the condition is false: every m = off. (b) unknown with on_unknown="on": read as true, m = 1.
ROWS = (part("a", OFF), part("b", Fraction(1)))

if __name__ == "__main__":
    print(*ROWS, sep="\n")
