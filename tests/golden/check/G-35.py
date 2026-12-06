"""G-35 by arithmetic only (spec 8.2, 5.6.11): return of capital and a net dividend unwithheld.

Run it: `uv run python tests/golden/check/G-35.py` prints one row per part and session. No
loops, classes or engine imports (`tests/golden/test_handcalc_self.py`). Integers and exact
fractions, won.
"""

from fractions import Fraction
from typing import Any

QTY = 100
RATE = Fraction("0.154")  # [dividends] withholding for KR
capital = QTY * 300  # (a) return_of_capital: the same path, never withheld
net = QTY * 500  # (b) gross_or_net = net: withholding 0
gross = QTY * 500  # (c) gross: withheld on the ex-date
withheld = int(gross * RATE)  # 7,700 exactly, no rounding to do


def ex_date(part: str, amount: int, tax: int) -> dict[str, Any]:
    return {"part": part, "session": "2024-04-01", "distributions_minor": amount,
            "taxes_minor": -tax, "receivable_minor": amount - tax, "cash_minor": 0}  # fmt: skip


def pay_date(part: str, cash: int) -> dict[str, Any]:
    """The receivable becomes cash; no bridge line moves."""
    return {"part": part, "session": "2024-04-05", "distributions_minor": 0, "taxes_minor": 0,
            "receivable_minor": 0, "cash_minor": cash}  # fmt: skip


ROWS = (
    ex_date("a", capital, 0),
    pay_date("a", capital),
    ex_date("b", net, 0),
    pay_date("b", net),
    ex_date("c", gross, withheld),
    pay_date("c", gross - withheld),
)

if __name__ == "__main__":
    print(*ROWS, sep="\n")
