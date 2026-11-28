"""G-46 by arithmetic only (spec 8.2, 5.6.11): a split and a cash dividend on one ex-date.

Run it: `uv run python tests/golden/check/G-46.py` prints one row per session. No loops, classes
or engine imports (`tests/golden/test_handcalc_self.py`). Integers only, amounts in cents.
"""

from typing import Any

QTY, NUM, DEN, PER_SHARE = 100, 2, 1, 100  # 100 shares, 2-for-1, 1.00 a share
CLOSE_BEFORE, CLOSE_EX = 5_000, 2_450

# The ex-date's session start (5.6.3 (1)(a), (b)): the split changes the holding; the dividend
# is q x D with q the holding of the evening before, a receivable at once (terms known).
qty = QTY * NUM // DEN
dividend = QTY * PER_SHARE
wrong = qty * PER_SHARE  # on the holding after the split: not this
assert dividend != wrong


def row(session: str, held: int, close: int, receivable: int, cash: int) -> dict[str, Any]:
    return {"session": session, "qty": held, "receivable_minor": receivable,
            "cash_minor": cash, "nav_minor": held * close + receivable + cash}  # fmt: skip


ROWS = (
    row("2024-03-01", QTY, CLOSE_BEFORE, 0, 0),
    row("2024-03-04", qty, CLOSE_EX, dividend, 0),
    row("2024-03-11", qty, CLOSE_EX, 0, dividend),  # the pay date: receivable -> cash
    {"metric": "dividend_on_split_holding_wrong", "value_minor": wrong},
)

if __name__ == "__main__":
    print(*ROWS, sep="\n")
