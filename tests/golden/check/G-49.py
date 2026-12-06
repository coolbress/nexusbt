"""G-49 by arithmetic only (spec 8.2, 5.6.7, 5.6.8, 5.6.9): the fee costs one share.

Run it: `uv run python tests/golden/check/G-49.py` prints the net run, the gross run and the
split of their difference. No loops, classes or engine imports
(`tests/golden/test_handcalc_self.py`). Integers and exact fractions, won.
"""

from fractions import Fraction
from math import floor
from typing import Any

CASH, PRICE, FEE, CLOSE = 1_000_000, 10_000, 2, 11_000
target = CASH // PRICE  # floor_lot(w' x V / P), w' = 1.0
k = Fraction(CASH, target * PRICE + target * FEE)  # (1): cash / need(f), need(100) too big
bought = floor(k * target)  # 99: need(99) = 990,198 fits, so (2) has nothing to take off
commission = bought * FEE
net_cash = CASH - bought * PRICE - commission
net_nav = bought * CLOSE + net_cash
net_price_pnl = bought * CLOSE - bought * PRICE  # positions' change + the fill cash
gross_nav = target * CLOSE + CASH - target * PRICE


def run(name: str, filled: int, fee: int, cash: int, nav: int, pnl: int) -> dict[str, Any]:
    return {"run": name, "session": "2024-04-02", "filled_qty": filled,
            "cancelled_qty": target - filled, "commission_minor": fee, "cash_minor": cash,
            "nav_minor": nav, "price_pnl_minor": pnl, "costs_minor": -fee,
            "rounding_minor": nav - CASH - pnl + fee, "nav_change_minor": nav - CASH}  # fmt: skip


#: Direct cost = the cost rows; path effect = the rest of gross - net (5.7).
difference = {"run": "difference", "gross_minus_net_minor": gross_nav - net_nav,
              "direct_cost_minor": commission,
              "path_effect_minor": gross_nav - net_nav - commission}  # fmt: skip

ROWS = (
    run("net", bought, commission, net_cash, net_nav, net_price_pnl),
    run("gross", target, 0, CASH - target * PRICE, gross_nav, target * (CLOSE - PRICE)),
    difference,
)

if __name__ == "__main__":
    print(*ROWS, sep="\n")
