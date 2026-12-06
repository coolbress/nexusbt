"""G-25 by arithmetic only (spec 8.2, 5.6.12): an unsupported event on a held name.

Run it: `uv run python tests/golden/check/G-25.py` prints one row per part. No loops, classes
or engine imports (`tests/golden/test_handcalc_self.py`). Integers and exact fractions, won.
"""

from fractions import Fraction
from typing import Any

QTY, PREV_CLOSE = 100, 10_000
adjustment = int(QTY * PREV_CLOSE * (1 - Fraction("0.9")))  # q x prev_close x (1 - pf)


def stopped(part: str) -> dict[str, Any]:
    """E12 at the start of the effective session: nothing booked."""
    return {"part": part, "error": "E12", "run_completed": False, "cash_minor": None,
            "approximated": 0}  # fmt: skip


def completed(part: str, cash: int, approximated: int) -> dict[str, Any]:
    return {"part": part, "error": None, "run_completed": True, "cash_minor": cash,
            "approximated": approximated}  # fmt: skip


ROWS = (
    stopped("a"),  # held, unsupported = "fail"
    completed("b", 0, 0),  # not held: no stop
    completed("c", adjustment, 1),  # cash_at_adjustment
    stopped("d"),  # cash_at_adjustment without a price factor
)

if __name__ == "__main__":
    print(*ROWS, sep="\n")
