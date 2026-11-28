"""G-16 by arithmetic only (spec 8.2, 5.6.10): a 2:1 split, a pending order and a stop price.

Run it: `uv run python tests/golden/check/G-16.py` prints one row per changed item. No loops,
classes or engine imports (`tests/golden/test_handcalc_self.py`). Integers and exact fractions.
"""

from fractions import Fraction
from typing import Any

NUM, DEN = 2, 1
RHO = Fraction(NUM, DEN)
QTY, AVG_COST, PREV_CLOSE, PENDING, STOP = 100, 10_000, 10_400, 10, 9_000

qty = QTY * NUM // DEN
fraction = Fraction(QTY * NUM % DEN, DEN)
in_lieu = round(fraction * PREV_CLOSE / RHO)  # 5.6.10's formula; 0, since no fraction is left
pending_requested = PENDING * NUM // DEN
pending_remaining = PENDING * NUM // DEN  # nothing filled yet; lot 1
pending_cancelled = pending_requested - 0 - pending_remaining
exit_qty = qty  # 5.6.2a (3): the exit order is resized to the new sellable quantity
stop = STOP / RHO
assert stop.denominator == 1, "4,500: a whole price, on every tick up to 500"


def row(item: str, before: int | None, after: int) -> dict[str, Any]:
    return {"item": item, "before": before, "after": after}


ROWS = (
    row("holding_qty", QTY, qty),
    row("avg_cost", AVG_COST, int(AVG_COST / RHO)),
    row("cash_in_lieu_minor", None, in_lieu),
    row("pending_requested_qty", PENDING, pending_requested),
    row("pending_remaining_qty", PENDING, pending_remaining),
    row("pending_cancelled_qty", 0, pending_cancelled),
    row("exit_remaining_qty", QTY, exit_qty),
    row("exit_stop_price", STOP, int(stop)),
)

if __name__ == "__main__":
    print(*map("{0[item]:<22} {0[before]!s:>6} -> {0[after]}".format, ROWS), sep="\n")
