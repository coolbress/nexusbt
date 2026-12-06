"""G-21 by arithmetic only (spec 8.2, 5.6.11): a missing pay date, paid on the declared date.

Run it: `uv run python tests/golden/check/G-21.py` prints one row per part and session. No
loops, classes or engine imports (`tests/golden/test_handcalc_self.py`). Integers and dates
only, won.
"""

from datetime import date, timedelta
from typing import Any

QTY, PER_SHARE = 100, 500
dividend = QTY * PER_SHARE  # q x D for the holding of the evening before the ex-date
EX_DATE = date(2024, 4, 1)
declared_a = EX_DATE.isoformat()  # {"rule": "ex_date"}
declared_b = (EX_DATE + timedelta(days=5)).isoformat()  # {"calendar_days": 5}: a Saturday


def row(part: str, session: str, pay_date: str, close: int, receivable: int,
        cash: int) -> dict[str, Any]:  # fmt: skip
    return {"part": part, "session": session, "pay_date": pay_date,
            "pay_date_status": "declared", "receivable_minor": receivable, "cash_minor": cash,
            "nav_minor": QTY * close + receivable + cash}  # fmt: skip


ROWS = (
    row("a", "2024-03-29", declared_a, 10_000, 0, 0),
    row("a", "2024-04-01", declared_a, 9_500, 0, dividend),  # made and paid at its start
    row("b", "2024-03-29", declared_b, 10_000, 0, 0),
    row("b", "2024-04-01", declared_b, 9_500, dividend, 0),  # a receivable until paid
    row("b", "2024-04-05", declared_b, 9_500, dividend, 0),
    row("b", "2024-04-08", declared_b, 9_500, 0, dividend),  # first session on or after 04-06
)

if __name__ == "__main__":
    print(*ROWS, sep="\n")
