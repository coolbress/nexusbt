"""G-44 by arithmetic only (spec 8.2, 5.6.11, 5.3.3a (7)): a dividend cancelled after the ex-date.

Run it: `uv run python tests/golden/check/G-44.py` prints one row per session. No loops,
classes or engine imports (`tests/golden/test_handcalc_self.py`). Integers only, won.
"""

from typing import Any

QTY = 100
booked = QTY * 500  # the receivable of the ex-date
reversal = 0 - booked  # r2 effect (cancelled: none) - r1 effect, booked once on 04-15


def row(session: str, close: int, receivable: int, distributions: int,
        corrections: int) -> dict[str, Any]:  # fmt: skip
    return {"session": session, "receivable_minor": receivable, "cash_minor": 0,
            "distributions_minor": distributions, "action_corrections_minor": corrections,
            "nav_minor": QTY * close + receivable}  # fmt: skip


ROWS = (
    row("2024-03-29", 10_000, 0, 0, 0),
    row("2024-04-01", 9_500, booked, booked, 0),  # the ex-date
    row("2024-04-12", 9_500, booked, 0, 0),  # cancelled this evening
    row("2024-04-15", 9_500, booked + reversal, 0, reversal),  # the reversing entry
    row("2024-04-26", 9_500, 0, 0, 0),  # the pay date: nothing paid
)

if __name__ == "__main__":
    print(*ROWS, sep="\n")
