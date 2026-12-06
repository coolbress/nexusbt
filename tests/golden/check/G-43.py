"""G-43 by arithmetic only (spec 8.2, 5.6.11, 5.3.3a (7)): an amount amended after payment.

Run it: `uv run python tests/golden/check/G-43.py` prints one row per session. No loops,
classes or engine imports (`tests/golden/test_handcalc_self.py`). Integers only, won.
"""

from typing import Any

QTY = 100
first = QTY * 500  # version 1, booked on the ex-date and paid on 04-05
correction = QTY * 450 - first  # r2 effect - r1 effect, booked once on 05-02


def row(session: str, close: int, receivable: int, cash: int, distributions: int,
        corrections: int) -> dict[str, Any]:  # fmt: skip
    return {"session": session, "receivable_minor": receivable, "cash_minor": cash,
            "distributions_minor": distributions, "action_corrections_minor": corrections,
            "nav_minor": QTY * close + receivable + cash}  # fmt: skip


ROWS = (
    row("2024-03-29", 10_000, 0, 0, 0, 0),
    row("2024-04-01", 9_500, first, 0, first, 0),  # the ex-date
    row("2024-04-05", 9_500, 0, first, 0, 0),  # paid
    row("2024-04-30", 9_500, 0, first, 0, 0),  # April is not rewritten
    row("2024-05-02", 9_500, 0, first + correction, 0, correction),  # the cash correction
    row("2024-05-03", 9_500, 0, first + correction, 0, 0),  # once, not again
)

if __name__ == "__main__":
    print(*ROWS, sep="\n")
