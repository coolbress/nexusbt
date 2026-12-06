"""G-111 by arithmetic only (spec 8.2, 5.6.11): a pay date before the ex-date.

Run it: `uv run python tests/golden/check/G-111.py` prints one row per session. No loops,
classes or engine imports (`tests/golden/test_handcalc_self.py`). Integers and dates only, won.
"""

from datetime import date
from typing import Any

HELD, BOUGHT, PER_SHARE, CASH = 10, 10, 500, 100_000
dividend = HELD * PER_SHARE  # the holding at the 03-29 close; the shares bought 04-01 earn none
bought_cost = BOUGHT * 9_500  # filled at the 04-01 open
pay_used = max(date(2024, 3, 28), date(2024, 4, 1)).isoformat()  # max(pay_date, ex_date)


def before(session: str) -> dict[str, Any]:
    """A session before the ex-date: nothing booked, the pay date 03-28 included."""
    return {"session": session, "qty": HELD, "dividend_minor": 0, "receivable_minor": 0,
            "cash_minor": CASH, "nav_minor": HELD * 10_000 + CASH, "pay_date_used": None,
            "pay_before_ex": None, "e30": None}  # fmt: skip


#: The ex-date: receivable made and paid at its start, then the buy at the open.
ex_date = {"session": "2024-04-01", "qty": HELD + BOUGHT, "dividend_minor": dividend,
           "receivable_minor": 0, "cash_minor": CASH + dividend - bought_cost,
           "nav_minor": (HELD + BOUGHT) * 9_500 + CASH + dividend - bought_cost,
           "pay_date_used": pay_used, "pay_before_ex": 1, "e30": 1}  # fmt: skip

ROWS = (before("2024-03-28"), before("2024-03-29"), ex_date)

if __name__ == "__main__":
    print(*ROWS, sep="\n")
