"""G-22 by arithmetic only (spec 8.2, 5.6.13): a delisting under each policy.

Run it: `uv run python tests/golden/check/G-22.py` prints one row per delistings row and policy.
No loops, classes or engine imports (`tests/golden/test_handcalc_self.py`). Exact fractions,
amounts in cents.
"""

from fractions import Fraction
from typing import Any

QTY, REF = 100, 5_000  # no distribution: ref_units = ref* = ref_price
OBSERVED = Fraction("-0.4")
POLICY, LO, HI = Fraction("-0.3"), Fraction("-0.8"), Fraction("-0.1")


def row(kind: str, policy: str, r: Fraction) -> dict[str, Any]:
    """5.6.13: terminal = q x ref x (1 + r), r by the policy table."""
    return {"row": kind, "policy": policy, "r": float(r),
            "terminal_minor": int(QTY * REF * (1 + r))}  # fmt: skip


ROWS = (
    row("observed", "observed_then_policy", OBSERVED),  # an observed row: always ret_observed
    row("observed", "observed_only", OBSERVED),
    row("observed", "lo", OBSERVED),
    row("observed", "hi", OBSERVED),
    row("estimated", "observed_then_policy", POLICY),
    row("estimated", "observed_only", Fraction(0)),  # the last price
    row("estimated", "lo", LO),
    row("estimated", "hi", HI),
)

if __name__ == "__main__":
    print(*ROWS, sep="\n")
