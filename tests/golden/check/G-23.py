"""G-23 by arithmetic only (spec 8.2, 5.6.13): a delisting after a three-month halt.

Run it: `uv run python tests/golden/check/G-23.py` prints one row per session. No loops,
classes or engine imports (`tests/golden/test_handcalc_self.py`). Integers and exact
fractions, won.
"""

from fractions import Fraction
from typing import Any

QTY, LAST_CLOSE = 50, 20_000
REF = LAST_CLOSE  # `ref_price` is the last valid close; no distribution: ref_units = ref*
terminal = int(QTY * REF * (1 + Fraction("-0.6")))  # basis (b): q x ref x (1 + r)


def row(session: str, qty: int, *, cash: int) -> dict[str, Any]:
    """Before x the holding is valued at the last valid close (the stale mark)."""
    return {"session": session, "qty": qty, "holding_value_minor": qty * LAST_CLOSE,
            "cash_minor": cash, "receivable_minor": 0,
            "nav_minor": qty * LAST_CLOSE + cash}  # fmt: skip


ROWS = (
    row("2024-03-04", QTY, cash=0),  # the last trading day
    row("2024-03-05", QTY, cash=0),  # the halt begins
    row("2024-04-15", QTY, cash=0),
    row("2024-05-31", QTY, cash=0),  # the last session before x
    row("2024-06-03", 0, cash=terminal),  # x (Saturday 06-01's): removed and paid at its start
)

if __name__ == "__main__":
    print(*ROWS, sep="\n")
