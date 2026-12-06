"""G-47 by arithmetic only (spec 8.2, 5.6.12): lapsed rights, the quantity unchanged.

Run it: `uv run python tests/golden/check/G-47.py` prints one row per session. No loops,
classes or engine imports (`tests/golden/test_handcalc_self.py`). Integers and exact
fractions, won.
"""

from fractions import Fraction
from typing import Any

QTY, PREV_CLOSE = 100, 10_000
estimate = int(QTY * PREV_CLOSE * (1 - Fraction("0.95")))  # q x prev_close x (1 - price_factor)


def row(session: str, close: int, lapsed: int, value: int) -> dict[str, Any]:
    """The holding and the cash never move: the estimate is recorded, not booked."""
    return {"session": session, "qty": QTY, "cash_minor": 0, "receivable_minor": 0,
            "rights_lapsed": lapsed, "rights_lapsed_value_minor": value,
            "nav_minor": QTY * close}  # fmt: skip


ROWS = (
    row("2024-03-29", PREV_CLOSE, 0, 0),
    row("2024-04-01", 9_500, 1, estimate),  # the effective session: share factor 1
)

if __name__ == "__main__":
    print(*ROWS, sep="\n")
