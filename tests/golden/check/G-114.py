"""G-114 by arithmetic only (spec 8.2): liquidation trading has no price limit.

Run it: `uv run python tests/golden/check/G-114.py` prints the two sells under
`admin_status = liquidation_trading` and under `normal`. No loops, classes or engine imports
(`tests/golden/test_handcalc_self.py`). Exact fractions.
"""

from fractions import Fraction
from math import floor
from operator import itemgetter
from typing import Any

REF = 10_000  # won, tradability_daily.reference_price
PCT = Fraction(30, 100)
TOL = Fraction(5, 1000)  # [execution] kr_limit_tolerance, the default
HELD = 100  # shares; an at=open sell of 50 and an at=close sell of 50
OPEN, CLOSE = 4_000, 3_500
VOLUME = 100_000  # the session's, and each of the 20 sessions before it
ETA, PSI = Fraction(5, 100), Fraction(10, 100)  # the 5.6.6 defaults

SELL_OPEN, SELL_CLOSE = HELD // 2, HELD - HELD // 2
# The cap is shared by the two sells (one physical direction, 5.6.6) and is above both.
cap = floor(min(ETA * VOLUME, PSI * VOLUME))
assert cap >= SELL_OPEN + SELL_CLOSE, "both sells fit under the shared cap"
# normal: D = ref x 0.7 = 7,000 on the 10-won grid; the open sell is blocked when O <= D x
# (1 + tol), the close sell when C <= D with no locked_down column (5.6.5).
D = REF * (1 - PCT)
assert D.denominator == 1, "D is a whole won"
assert int(D) % 10 == 0, "D is on the 10-won grid"
assert OPEN <= D * (1 + TOL), "normal: the open sell is blocked(limit_down)"
assert CLOSE <= D, "normal: the close sell is blocked(limit_down)"
# liquidation_trading: no U or D, so neither limit row applies; halts, obs_status and the cap do.

COLUMNS = ("admin_status", "order", "event", "fill_qty", "fill_price", "proceeds_minor",
           "liquidation_trading_fills")  # fmt: skip
ROWS: tuple[dict[str, Any], ...] = (
    {"admin_status": "liquidation_trading", "order": "sell at=open", "event": None,
     "fill_qty": SELL_OPEN, "fill_price": OPEN, "proceeds_minor": SELL_OPEN * OPEN,
     "liquidation_trading_fills": 1},
    {"admin_status": "liquidation_trading", "order": "sell at=close", "event": None,
     "fill_qty": SELL_CLOSE, "fill_price": CLOSE, "proceeds_minor": SELL_CLOSE * CLOSE,
     "liquidation_trading_fills": 2},
    {"admin_status": "normal", "order": "sell at=open", "event": "blocked(limit_down)",
     "fill_qty": 0, "fill_price": None, "proceeds_minor": 0, "liquidation_trading_fills": 0},
    {"admin_status": "normal", "order": "sell at=close", "event": "blocked(limit_down)",
     "fill_qty": 0, "fill_price": None, "proceeds_minor": 0, "liquidation_trading_fills": 0},
)  # fmt: skip


def line(values: Any) -> str:
    return "{!s:<20} {!s:<13} {!s:<19} {!s:>8} {!s:>10} {!s:>14} {!s:>25}".format(*values)


if __name__ == "__main__":
    print(f"D {D}, open threshold D x (1 + tol) = {float(D * (1 + TOL))}, cap {cap}")
    print(line(COLUMNS))
    print("\n".join(map(line, map(itemgetter(*COLUMNS), ROWS))))
