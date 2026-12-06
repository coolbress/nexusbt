"""G-42 by arithmetic only (spec 8.2, 5.6.13, 5.6.9): a recovery published two months late.

Run it: `uv run python tests/golden/check/G-42.py` prints one row per session: months 10 and 11
leave the recovery out of `decision_value`, month 12 holds it as a receivable. No loops,
classes or engine imports (`tests/golden/test_handcalc_self.py`). Integers and exact
fractions, won.
"""

from fractions import Fraction
from typing import Any

QTY, CASH, LAST_CLOSE = 100, 20_000, 1_000
terminal = int(QTY * LAST_CLOSE * (1 + Fraction("-0.95")))  # basis (b): q x ref x (1 + r)


def row(session: str, qty: int, *, known: int, later: int) -> dict[str, Any]:
    """`known`: the receivable of public amount; `later`: the amount not yet public that day."""
    decision = CASH + qty * LAST_CLOSE + known
    return {"session": session, "qty": qty, "receivable_minor": known,
            "entitlement_after_fact_minor": later, "cash_minor": CASH,
            "decision_value_minor": decision, "nav_economic_minor": decision + later}  # fmt: skip


ROWS = (
    row("2024-10-14", QTY, known=0, later=0),  # the last trading day
    row("2024-10-18", QTY, known=0, later=0),  # halted before x: the stale close
    row("2024-10-21", 0, known=0, later=terminal),  # x: holding removed, amount not public
    row("2024-10-31", 0, known=0, later=terminal),  # month 10: left out of decision_value
    row("2024-11-29", 0, known=0, later=terminal),  # month 11: the same
    row("2024-12-06", 0, known=0, later=terminal),
    row("2024-12-09", 0, known=terminal, later=0),  # published Saturday 12-07: a receivable
    row("2024-12-30", 0, known=terminal, later=0),  # month 12: paid on 2025-01-10
)

if __name__ == "__main__":
    print(*ROWS, sep="\n")
