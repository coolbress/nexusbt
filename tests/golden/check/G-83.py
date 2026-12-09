"""G-83 by arithmetic only (spec 8.2, 5.5.1a): `size.stop_risk`.

Run it: `uv run python tests/golden/check/G-83.py` prints, per part, the raw weight, the scale,
the weight each name ends with and their sum. No loops, classes or engine imports
(`tests/golden/test_handcalc_self.py`). Exact fractions.
"""

from fractions import Fraction
from typing import Any

W_RAW = Fraction(1, 100) / Fraction(5, 100)  # risk_pct / stop_pct = 0.2


def part(name: str, n: int, cap: Fraction | None) -> dict[str, Any]:
    """`n` names, `max_weight` `cap` (None: no cap); the scale applies after the cap."""
    capped = W_RAW if cap is None else min(W_RAW, cap)
    total = n * capped
    scale = 1 / total if total > 1 else Fraction(1)  # 1 / sum w when sum w > 1
    return {"part": name, "w_raw": round(float(W_RAW), 6), "scale": round(float(scale), 6),
            "weight_each": round(float(capped * scale), 6),
            "sum": round(float(total * scale), 6)}  # fmt: skip


ROWS = (part("a", 4, Fraction(1, 10)), part("b", 12, None))

if __name__ == "__main__":
    print(*ROWS, sep="\n")
