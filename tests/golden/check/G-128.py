"""G-128 by arithmetic only (spec 8.2, 5.7): per-year values from a CAGR under one year.

Run it: `uv run python tests/golden/check/G-128.py` prints one line per value. No loops,
classes or engine imports (`tests/golden/test_handcalc_self.py`).
"""

from datetime import date
from typing import Any

YEAR, ANNUAL = 365, 252  # 5.7: under one year is D < 365; the volatility row's 252
START, END, SESSIONS = date(2024, 1, 2), date(2024, 7, 1), 120
days = (END - START).days
assert days < YEAR, "under one year: nothing derived from the CAGR is annualised"

# (a) the portfolio's and the benchmark's period returns.
R, R_BENCH = 0.04, 0.02
excess_over_period = (1 + R) / (1 + R_BENCH) - 1
excess_annualised_wrong = ((1 + R) / (1 + R_BENCH)) ** (ANNUAL / SESSIONS) - 1

# (b) gross and net period returns.
GROSS, NET = 0.05, 0.04
cost_drag = GROSS - NET
drag_annualised_wrong = (1 + GROSS) ** (365.25 / days) - (1 + NET) ** (365.25 / days)
assert round(drag_annualised_wrong, 6) != round(cost_drag, 6)


def row(part: str, metric: str, value: Any) -> dict[str, Any]:
    return {"part": part, "metric": metric, "value": value}


ROWS = (
    row("period", "calendar_days", days),
    row("a", "geometric_excess", "n/a (under one year)"),
    row("a", "excess_over_period", round(excess_over_period, 6)),
    row("a", "arithmetic_excess_label", f"under one year: {SESSIONS} sessions"),
    row("a", "geometric_excess_annualised_wrong", round(excess_annualised_wrong, 6)),
    row("b", "cost_drag", round(cost_drag, 6)),
    row("b", "cost_drag_basis", "over the period"),
    row("b", "cost_drag_annualised_wrong", round(drag_annualised_wrong, 6)),
)

if __name__ == "__main__":
    print(*map("{0[part]:<6} {0[metric]:<33} {0[value]}".format, ROWS), sep="\n")
