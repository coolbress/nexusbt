"""G-58 by arithmetic only (spec 8.2): each cost component rounded once, by its own rule.

Run it: `uv run python tests/golden/check/G-58.py` prints, under the KR pack and under the
`half_up` tax override, each component before and after rounding, the cash and NAV change and
the bridge's lines. No loops, classes or engine imports (`tests/golden/test_handcalc_self.py`).
Exact fractions, so 23.575 is 23.575 and not a float near it.
"""

from fractions import Fraction
from math import floor
from typing import Any

PRICE = 10_250  # won: the sell's open, the close before and the close of the session
QTY = 1  # shares sold, the whole holding
TAX_BPS = 23  # the case's sell tax, 0.23%
HALF_SPREAD_BPS = 5  # flat bars: the estimate is 0, clipped up to the KR pack's floor
COMMISSION_BPS = 0  # the case's own; the impact is 0 too (flat closes, no volatility)


def down(x: Fraction) -> int:
    """The pack's `down`, unit 1 won: toward zero (every amount here is above 0)."""
    return floor(x)


def half_up(x: Fraction) -> int:
    """5.6.1's half up, unit 1 won, on a magnitude."""
    return floor(x + Fraction(1, 2))


proceeds = Fraction(QTY * PRICE)
tax = proceeds * TAX_BPS / 10_000
spread = proceeds * HALF_SPREAD_BPS / 10_000
commission = proceeds * COMMISSION_BPS / 10_000
assert tax == Fraction(23_575, 1_000), "8.2: 23.575 won"
# The bridge's `costs` line is the components' unrounded sum, rounded once half up (5.6.9).
costs_line = -half_up(commission + tax + spread)
# The share's value at the close before, and after the sell (none held).
value_before, value_after = QTY * PRICE, 0
price_pnl = (value_after - value_before) + half_up(proceeds)  # the fill valued at its price


def run(name: str, tax_mode: str, tax_minor: int) -> dict[str, Any]:
    spread_minor, commission_minor = half_up(spread), down(commission)
    booked = commission_minor + tax_minor + spread_minor  # the cost rows' minor amounts
    cash_change = half_up(proceeds) - booked
    nav_change = cash_change + value_after - value_before
    rounding = -booked - costs_line  # rows' minor amounts less the line (5.6.9)
    assert price_pnl + costs_line + rounding == nav_change, "the bridge closes (INV-06)"
    return {"run": name, "tax_mode": tax_mode, "tax_unrounded": float(tax),
            "tax_minor": tax_minor, "spread_unrounded": float(spread),
            "spread_minor": spread_minor, "commission_minor": commission_minor,
            "impact_minor": 0, "proceeds_minor": half_up(proceeds),
            "cash_change_minor": cash_change, "nav_change_minor": nav_change,
            "price_pnl": price_pnl, "costs": costs_line, "rounding": rounding}  # fmt: skip


ROWS = (
    run("pack", "down", down(tax)),
    run("tax_half_up", "half_up", half_up(tax)),
)

if __name__ == "__main__":
    print(*ROWS, sep="\n")
