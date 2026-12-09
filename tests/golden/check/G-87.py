"""G-87 by arithmetic only (spec 8.2, INV-23, 5.5.2a): risk off, and `screen` without an account.

Run it: `uv run python tests/golden/check/G-87.py` prints, per part, the weight each of the two
names ends with, the brake's m and DD where it is evaluated, and the counts, error and report
line the row names. No loops, classes or engine imports (`tests/golden/test_handcalc_self.py`).
Exact fractions.
"""

from fractions import Fraction
from typing import Any

TARGET = Fraction(1, 2)  # each of the two names' canonical target_weight
OFF = Fraction(20, 100)  # the brake's `off`; `on` 0.10 is not read in this case
PEAK, NOW = Fraction(110), Fraction(85)  # the ledger's NAV peak and NAV now
DD = 1 - NOW / PEAK  # 0.227273
M_LEDGER = 0 if DD >= OFF else 1  # normal -> braked at DD >= off: m = floor = 0
assert M_LEDGER == 0  # (c): the brake trips on the first evaluation
NOT_EVALUATED = "drawdown_brake: not evaluated (no account)"


def part(
    name: str, weight: Fraction, m: int | None, dd: Fraction | None, **rest: Any
) -> dict[str, Any]:
    return {"part": name, "final_weight_each": round(float(weight), 6), "m": m,
            "dd": None if dd is None else round(float(dd), 6), **rest}  # fmt: skip


ROWS = (
    # (a) no account rule: the layer is not called, final_weight is target_weight itself.
    part("a", TARGET, None, None, risk_state_rows=0, skips_rows=None, error=None, line=None),
    # (b) screen with no ledger: not evaluated, one skips row, E42, the target stays canonical.
    part(
        "b", TARGET, None, None, risk_state_rows=None, skips_rows=1, error="E42", line=NOT_EVALUATED
    ),
    # (c) screen --ledger: braked, m = 0, final_weight = m x target_weight.
    part(
        "c",
        M_LEDGER * TARGET,
        M_LEDGER,
        DD,
        risk_state_rows=None,
        skips_rows=None,
        error=None,
        line=None,
    ),
)

if __name__ == "__main__":
    print(*ROWS, sep="\n")
