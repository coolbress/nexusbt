"""G-66 by arithmetic only (spec 8.2, 5.6.7): the target gap that lot rounding leaves.

Run it: `uv run python tests/golden/check/G-66.py` prints, per part, `rounding_gap`, its part
from the names at 0 shares, `n_zero_lot_targets`, `target_gap` and E37. No loops, classes or
engine imports (`tests/golden/test_handcalc_self.py`). Exact fractions.
"""

from fractions import Fraction
from math import floor
from typing import Any

W = Fraction(1, 30)  # each of the 30 equal weights; no cost reserve, so w' = w


def shares(v: int, price: int) -> int:
    """T_i = floor_lot(w' x V / P), lot 1 (5.6.7)."""
    return floor(W * v / price)


def part(name: str, v: int, n_dear: int, dear: int, n_cheap: int, cheap: int) -> dict[str, Any]:
    """One decision: n_dear names at `dear` won and n_cheap at `cheap`, 30 in all."""
    assert n_dear + n_cheap == 30
    held_dear = Fraction(n_dear * shares(v, dear) * dear, v)  # weight held after rounding
    held_cheap = Fraction(n_cheap * shares(v, cheap) * cheap, v)
    rounding_gap = 1 - held_dear - held_cheap
    zero_lot = n_dear * W if shares(v, dear) == 0 else Fraction(0)
    assert shares(v, cheap) > 0
    # 1/2 sum |w - T P / V|: every name here is at or under its target.
    target_gap = (n_dear * W - held_dear + n_cheap * W - held_cheap) / 2
    return {"part": name, "rounding_gap": round(float(rounding_gap), 6),
            "zero_lot_share": round(float(zero_lot), 6),
            "n_zero_lot_targets": n_dear if shares(v, dear) == 0 else 0,
            "target_gap": round(float(target_gap), 6),
            "warning": "E37" if rounding_gap > Fraction(5, 100) else None}  # fmt: skip


ROWS = (
    part("a", 30_000_000, 1, 1_500_000, 29, 10_000),
    part("b", 10_000_000, 5, 400_000, 25, 10_000),
)

if __name__ == "__main__":
    print(*ROWS, sep="\n")
