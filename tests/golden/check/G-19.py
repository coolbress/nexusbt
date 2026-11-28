"""G-19 by arithmetic only (spec 8.2, 5.6.11): a cash dividend from ex-date to pay date.

Run it: `uv run python tests/golden/check/G-19.py` prints one row per session. No loops, classes
or engine imports (`tests/golden/test_handcalc_self.py`). Integers only, won.
"""

from typing import Any

QTY, PER_SHARE = 100, 500
dividend = QTY * PER_SHARE  # q x D for the holding of the evening before the ex-date


def row(session: str, close: int, receivable: int, cash: int) -> dict[str, Any]:
    return {"session": session, "qty": QTY, "receivable_minor": receivable, "cash_minor": cash,
            "nav_minor": QTY * close + receivable + cash}  # fmt: skip


ROWS = (
    row("2020-01-03", 10_000, 0, 0),
    row("2020-01-06", 9_500, dividend, 0),  # the ex-date: a receivable at once (terms known)
    row("2020-01-08", 9_500, dividend, 0),
    row("2020-01-09", 9_500, 0, dividend),  # the pay date: receivable -> cash
)

if __name__ == "__main__":
    print(*ROWS, sep="\n")
