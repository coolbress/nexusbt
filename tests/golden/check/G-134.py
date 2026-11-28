"""G-134 by arithmetic only (spec 8.2, 5.6.7): ruin in a long-only run.

Run it: `uv run python tests/golden/check/G-134.py` prints one line per value. No loops, classes
or engine imports (`tests/golden/test_handcalc_self.py`).
"""

from typing import Any

QTY, BOUGHT_AT, CASH, TERMINAL = 100, 10.0, 0.0, 0.0
NA = "n/a (ruin)"
nav_before = CASH + QTY * BOUGHT_AT
value = CASH + QTY * TERMINAL  # decision_value once A's terminal value is in it


def ruined(decision_value: float, *, pending: bool) -> bool:
    """5.6.7, a long-only sleeve: 0 or below with nothing still owed to it, an entitlement of
    unknown amount included."""
    return decision_value <= 0 and not pending


assert ruined(value, pending=False)  # (a): at x
b_unknown = ruined(CASH + 0.0, pending=True)  # (b): x .. x+2, the amount left out and pending
assert ruined(value, pending=False)  # (b): at x+3, the amount is 0
ruin_return = value / nav_before - 1  # (c): defined, from a positive NAV
later_return = None if value <= 0 else 0.0  # a NAV of 0 divides nothing
# What 5.7's CAGR formula alone would give over the run's 400 days: the -100% not printed.
cagr_formula: float = (value / nav_before) ** (365.25 / 400) - 1


def row(part: str, metric: str, v: Any) -> dict[str, Any]:
    return {"part": part, "metric": metric, "value": v}


ROWS = (
    row("a", "decision_value", value),
    row("a", "ruined_at", "x"),
    row("a", "cagr", NA),
    row("a", "cagr_wrong", cagr_formula),
    row("a", "sharpe", NA),
    row("a", "sortino", NA),
    row("a", "max_drawdown", NA),
    row("a", "psr", NA),
    row("a", "dsr", NA),
    row("b", "ruined_while_amount_unknown", b_unknown),
    row("b", "ruined_at", "x+3"),
    row("c", "return_at_ruin_session", ruin_return),
    row("c", "nav_after", value),
    row("c", "return_after", later_return),
    row("c", "return_after_reason", "ruined"),
)

if __name__ == "__main__":
    print(*map("{0[part]} {0[metric]:<28} {0[value]}".format, ROWS), sep="\n")
