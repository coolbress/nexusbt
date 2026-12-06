"""G-24 by arithmetic only (spec 8.2, 5.6.12, 5.6.1): mergers in whole shares, the rest in cash.

Run it: `uv run python tests/golden/check/G-24.py` prints one row per part. No loops, classes
or engine imports (`tests/golden/test_handcalc_self.py`). Integers and exact fractions, won.
"""

from fractions import Fraction
from typing import Any

NEW_PREV_CLOSE = 12_000


def merger(part: str, qty: int, num: int, den: int, per_share: int) -> dict[str, Any]:
    """(|q| x num) div den new shares; the rest of the division at the new previous close."""
    fraction_cash = int(Fraction((qty * num) % den, den) * NEW_PREV_CLOSE)
    consideration = qty * per_share
    return {"part": part, "old_qty": 0, "new_qty": (qty * num) // den,
            "fraction_cash_minor": fraction_cash, "consideration_minor": consideration,
            "distributions_minor": fraction_cash + consideration,
            "cancelled_orders": 1}  # fmt: skip


ROWS = (
    merger("a", 100, 29, 100, 0),  # stock merger: 29, not the float's 28
    merger("b", 250, 1, 3, 1_000),  # mixed merger: 83 shares, 4,000 + 250,000
)

if __name__ == "__main__":
    print(*ROWS, sep="\n")
