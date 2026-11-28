"""G-34 by arithmetic only (spec 8.2, 4.6, 5.6.10): a bonus issue, a paid capital reduction.

Run it: `uv run python tests/golden/check/G-34.py` prints one row per part and session. No
loops, classes or engine imports (`tests/golden/test_handcalc_self.py`). Integers only, won.
"""

from typing import Any

QTY = 100
# (a) bonus issue 3/2: the new shares are held and valued, and locked for sale to the pay date.
a_qty = QTY * 3 // 2
assert QTY * 3 % 2 == 0
a_new = a_qty - QTY
# (b) paid capital reduction 4/5 with 1,000 won a share held before the event.
b_qty = QTY * 4 // 5
assert QTY * 4 % 5 == 0
b_cash = QTY * 1_000


def row(part: str, session: str, qty: int, sellable: int, close: int, receivable: int,
        cash: int) -> dict[str, Any]:  # fmt: skip
    return {"part": part, "session": session, "qty": qty, "sellable_qty": sellable,
            "receivable_minor": receivable, "cash_minor": cash,
            "nav_minor": qty * close + receivable + cash}  # fmt: skip


ROWS = (
    row("a", "2020-01-03", QTY, QTY, 15_000, 0, 0),
    row("a", "2020-01-06", a_qty, a_qty - a_new, 10_000, 0, 0),
    row("b", "2020-01-03", QTY, QTY, 10_000, 0, 0),
    row("b", "2020-01-06", b_qty, b_qty, 11_250, b_cash, 0),
    row("b", "2020-01-09", b_qty, b_qty, 11_250, 0, b_cash),  # the pay date
)

if __name__ == "__main__":
    print(*ROWS, sep="\n")
