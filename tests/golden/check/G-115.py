"""G-115 by arithmetic only (spec 8.2, 5.6.12): a spun-off holding at 0 until its first bar.

Run it: `uv run python tests/golden/check/G-115.py` prints one row per session. No loops,
classes or engine imports (`tests/golden/test_handcalc_self.py`). Integers only, cents.
"""

from typing import Any

P_QTY, P_CLOSE = 100, 4_800  # 48.00 on each of the three sessions
s_qty = (P_QTY * 1) // 4  # (|q| x num) div den
s_first = s_qty * 800  # 25 x 8.00 on S's first bar


def row(session: str, s_value: int, unvalued: int, s_pnl: int) -> dict[str, Any]:
    """S counts at `s_value`: 0 before its first bar, in both series."""
    nav = P_QTY * P_CLOSE + s_value
    return {"session": session, "s_qty": s_qty, "s_value_minor": s_value,
            "s_unvalued": unvalued, "s_price_pnl_minor": s_pnl,
            "nav_decision_minor": nav, "nav_economic_minor": nav}  # fmt: skip


ROWS = (
    row("2024-06-03", 0, 1, 0),  # the effective session: unvalued, nothing from P's price
    row("2024-06-04", 0, 1, 0),
    row("2024-06-05", s_first, 0, s_first - 0),  # the first bar: its whole value in price_pnl
    {"run": "counts", "unvalued_holdings": 1 + 1, "e30": 1},  # one E30 for the run
)

if __name__ == "__main__":
    print(*ROWS, sep="\n")
