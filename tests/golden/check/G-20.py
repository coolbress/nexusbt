"""G-20 by arithmetic only (spec 8.2, 5.6.9, 5.6.11): a dividend amount published late.

Run it: `uv run python tests/golden/check/G-20.py` prints one row per series and session. No
loops, classes or engine imports (`tests/golden/test_handcalc_self.py`). Integers only, won.
"""

from typing import Any

ENTITLED, PER_SHARE, CLOSE_BEFORE, CLOSE_EX = 100, 500, 10_000, 9_500
amount = ENTITLED * PER_SHARE  # fixed by the holding of the evening before the ex-date
sale = 100 * CLOSE_EX  # the variant's sale at the 2020-01-07 open


def row(series: str, session: str, qty: int, close: int, cash: int, *, known: int,
        later: int) -> dict[str, Any]:  # fmt: skip
    """`known`: the receivable of known amount; `later`: the amount still unknown that day,
    which only `nav_economic` holds (5.6.9: an after-the-fact realised amount)."""
    decision = cash + qty * close + known
    return {"series": series, "session": session, "qty": qty, "receivable_minor": known,
            "cash_minor": cash, "nav_decision_minor": decision,
            "nav_economic_minor": decision + later}  # fmt: skip


ROWS = (
    row("base", "2020-01-03", 100, CLOSE_BEFORE, 0, known=0, later=0),
    row("base", "2020-01-06", 100, CLOSE_EX, 0, known=0, later=amount),
    row("base", "2020-01-10", 100, CLOSE_EX, 0, known=0, later=amount),
    row("base", "2020-01-13", 100, CLOSE_EX, 0, known=amount, later=0),  # published 01-10 late
    row("base", "2020-01-15", 100, CLOSE_EX, amount, known=0, later=0),  # the pay date
    row("variant", "2020-01-10", 0, CLOSE_EX, sale, known=0, later=amount),
    row("variant", "2020-01-13", 0, CLOSE_EX, sale, known=amount, later=0),
    row("variant", "2020-01-15", 0, CLOSE_EX, sale + amount, known=0, later=0),
)

if __name__ == "__main__":
    print(*ROWS, sep="\n")
