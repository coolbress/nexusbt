"""G-127 by arithmetic only (spec 8.2, 5.7): turnover under one year is the period's sum.

Run it: `uv run python tests/golden/check/G-127.py` prints one line per value. No loops,
classes or engine imports (`tests/golden/test_handcalc_self.py`).
"""

from datetime import date
from fractions import Fraction
from typing import Any

DAYS = (date(2024, 7, 1) - date(2024, 1, 2)).days
assert DAYS < 365, "G-127 is under one year"
# The first rebalance takes all cash into the book, then five rebalances of 0.1 each.
total = Fraction(1) + 5 * Fraction(1, 10)
# The form a run of a year or more prints, sum / elapsed years: not printed here. A 365-day
# year gives the same print.
per_year = float(total) / (DAYS / 365.25)
assert f"{per_year:.1f}" == f"{float(total) / (DAYS / 365):.1f}"


def row(metric: str, value: Any) -> dict[str, Any]:
    return {"metric": metric, "value": value}


ROWS = (
    row("calendar_days", DAYS),
    row("turnover_sum", float(total)),
    row("headline_costs_turnover", f"turnover {float(total):.1f}x over the period"),
    row("details_turnover_per_year",
        f"{float(total):.1f}x over the period (under one year, 5.7)"),
    row("per_year_form_not_printed", f"{per_year:.1f}x/yr"),
)  # fmt: skip

if __name__ == "__main__":
    print(*map("{0[metric]:<26} {0[value]}".format, ROWS), sep="\n")
