"""G-31 by arithmetic only (spec 8.2): a null open blocks the open buy, the next open fills it.

Run it: `uv run python tests/golden/check/G-31.py` prints the order and cash per session. No
loops, classes or engine imports (`tests/golden/test_handcalc_self.py`).
"""

from operator import itemgetter
from typing import Any

REQUESTED = 100  # shares, a market buy at=open, tif=gtc
CAPITAL = 10_000_000  # won; zero costs
OPEN_1 = None  # session 1's open is null: blocked(no_open), 0 filled, carried over (5.6.4)
OPEN_2 = 10_100

notional_2 = REQUESTED * OPEN_2
assert notional_2 <= CAPITAL, "the cash covers the buy"

COLUMNS = ("session", "event", "fill_qty", "fill_price", "filled_qty", "cancelled_qty",
           "remaining_qty", "status", "cash_minor")  # fmt: skip
ROWS = (
    {"session": 0, "event": "created", "fill_qty": None, "fill_price": None, "filled_qty": 0,
     "cancelled_qty": 0, "remaining_qty": REQUESTED, "status": "NEW", "cash_minor": CAPITAL},
    {"session": 1, "event": "blocked(no_open)", "fill_qty": 0, "fill_price": OPEN_1,
     "filled_qty": 0, "cancelled_qty": 0, "remaining_qty": REQUESTED, "status": "ACCEPTED",
     "cash_minor": CAPITAL},
    {"session": 2, "event": None, "fill_qty": REQUESTED, "fill_price": OPEN_2,
     "filled_qty": REQUESTED, "cancelled_qty": 0, "remaining_qty": 0, "status": "FILLED",
     "cash_minor": CAPITAL - notional_2},
)  # fmt: skip


def line(values: Any) -> str:
    return ("{!s:>7} {!s:<16} {!s:>8} {!s:>10} {!s:>10} {!s:>13} {!s:>13} {!s:<9} "
            "{!s:>10}").format(*values)  # fmt: skip


if __name__ == "__main__":
    print(line(COLUMNS))
    print(line(itemgetter(*COLUMNS)(ROWS[0])))
    print(line(itemgetter(*COLUMNS)(ROWS[1])))
    print(line(itemgetter(*COLUMNS)(ROWS[2])))
