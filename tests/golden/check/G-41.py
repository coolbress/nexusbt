"""G-41 by arithmetic only (spec 8.2): minimum commission and impact cut the buyable quantity.

Run it: `uv run python tests/golden/check/G-41.py` prints each cost component, the quantity
bought and the cash left, and what a sizing without the minimum commission would have done. No
loops, classes or engine imports (`tests/golden/test_handcalc_self.py`).
"""

from fractions import Fraction
from math import floor, log, sqrt
from operator import itemgetter
from typing import Any

REQUESTED = 1_000  # shares, a market buy at=open
OPEN = 1_000  # won, session 1's open (tick 1 below 2,000 won)
CASH = 1_000_000  # won, minor unit 1
ADV = 10_000  # 20 traded sessions of 10,000 before session 1
COMM_BPS, COMM_MIN = Fraction(15, 10), 1_000  # the case's commission row: 1.5 bp, at least 1,000
HALF_SPREAD_BPS = 5  # flat bars: the estimate S is 0, clipped up to the KR pack's 5 bp floor
Y = 0.5  # impact_y; a2 = 0.5 and a3 = 1 below, the defaults
# sigma: closes alternate 1,000 and 1,020 over sessions -20..0, so the 20 log returns are ten
# of +ln(1.02) and ten of -ln(1.02): mean 0, sample variance 20 x ln(1.02)^2 / 19 (ddof 1).
SIGMA = log(1.02) * sqrt(20 / 19)


def half_up(x: float) -> int:
    """Half up to a whole won, a half short by 1e-6 or less read as the half (5.6.1)."""
    return floor(x + 0.5 + 1e-6)


def costs(q: int, minimum: int) -> tuple[int, int, int, int]:
    """Notional and the buy's cost components in won (5.6.8 `realistic`, kappa 1, no tax).

    Commission rounds down (KR pack), spread and impact half up (no pack key: 5.6.1's default).
    A single fill: Q_before 0, so the impact is P x Y x sigma x q x (q / ADV)^0.5.
    """
    commission = floor(max(Fraction(minimum), q * OPEN * COMM_BPS / 10_000))
    spread = half_up(q * OPEN * HALF_SPREAD_BPS / 10_000)
    impact = half_up(OPEN * Y * SIGMA * q * sqrt(q / ADV))
    return q * OPEN, commission, spread, impact


def need(q: int, minimum: int = COMM_MIN) -> int:
    return sum(costs(q, minimum))


# 5.6.7 buy cash allocation: (1) k = min(1, cash / need(f)), q = floor(k x f); (2) one share off
# while need(q) > cash: not reached here.
k = min(Fraction(1), Fraction(CASH, need(REQUESTED)))
bought = floor(k * REQUESTED)
assert need(bought) <= CASH, "step (2) takes no share off"
notional, commission, spread, impact = costs(bought, COMM_MIN)
cash_after = CASH - need(bought)
assert cash_after >= 0, "INV-06: the fill leaves cash at 0 or above"
assert cash_after < need(bought + 1) - need(bought), "one more share would not fit"
# Counter-example, checked here and not an expected row (no run under 5.6.7 gives it): sizing as
# if the commission had no minimum buys one share more, and its true need is above the cash.
k_no_min = min(Fraction(1), Fraction(CASH, need(REQUESTED, minimum=0)))
bought_no_min = floor(k_no_min * REQUESTED)
assert bought_no_min > bought, "without the minimum, more shares are bought"
assert need(bought_no_min) > CASH, "and their true need is above the cash"

COLUMNS = ("fact", "value")
ROWS: tuple[dict[str, Any], ...] = (
    {"fact": "need_full_order_minor", "value": need(REQUESTED)},
    {"fact": "fill_qty", "value": bought},
    {"fact": "notional_minor", "value": notional},
    {"fact": "commission_minor", "value": commission},
    {"fact": "spread_minor", "value": spread},
    {"fact": "impact_minor", "value": impact},
    {"fact": "cash_after_minor", "value": cash_after},
    {"fact": "cancelled_qty", "value": REQUESTED - bought},
    {"fact": "status", "value": "CANCELLED"},
    {"fact": "event", "value": "qty_cancelled(insufficient_cash)"},
)


def line(values: Any) -> str:
    return "{!s:<34} {!s:>32}".format(*values)


if __name__ == "__main__":
    print(f"sigma {SIGMA:.9f}, k {float(k):.9f}, impact unrounded "
          f"{OPEN * Y * SIGMA * bought * sqrt(bought / ADV):.6f}")  # fmt: skip
    print(f"counter-example without the minimum: {bought_no_min} shares, cash "
          f"{CASH - need(bought_no_min)}")  # fmt: skip
    print(line(COLUMNS))
    print("\n".join(map(line, map(itemgetter(*COLUMNS), ROWS))))
