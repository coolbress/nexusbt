"""G-119 by arithmetic only (spec 8.2, 5.7): the metrics of the thin backtest.

Run it: `uv run python tests/golden/check/G-119.py` prints one line per value. No loops, classes
or engine imports (`tests/golden/test_handcalc_self.py`). Part (c) is in exact fractions: its
excess returns are whole multiples of 0.0001.
"""

from datetime import date
from fractions import Fraction
from math import sqrt
from typing import Any

ANNUAL, YEAR = 252, 365
ZERO_VARIANCE, UNDER = "n/a (zero variance)", "n/a (under one year)"

# (a) NAV 100 -> 121 over 731 calendar days; 247 sessions of returns with deviation 1%.
A_DAYS = (date(2021, 12, 30) - date(2019, 12, 30)).days
a_cagr: float = (121.0 / 100.0) ** (365.25 / A_DAYS) - 1
a_linear = (121.0 / 100.0 - 1) / (A_DAYS / 365.25)  # not compound: wrong
a_vol, a_vol_sessions = 0.01 * sqrt(ANNUAL), 0.01 * sqrt(247)

# (b) five returns of 0.0: nothing varies and nothing falls.
B_T = 5
b_mean = (0.0 + 0.0 + 0.0 + 0.0 + 0.0) / B_T
b_std = sqrt(5 * (0.0 - b_mean) ** 2 / (B_T - 1))
b_sharpe = ZERO_VARIANCE if b_std <= 0 else b_mean / b_std * sqrt(ANNUAL)
b_total = (1 + 0.0) ** B_T - 1

# (c) a flat NAV of 1,000,000 won; rf_t = 365 bp a year x days / 365, a 3-day gap before Monday.
C_NAV, RATE, DAY_COUNT = 1_000_000, Fraction(365, 10_000), 365
C0, C1, C2, C3, C4, C5 = (date(2024, 1, 10), date(2024, 1, 11), date(2024, 1, 12),
                          date(2024, 1, 15), date(2024, 1, 16), date(2024, 1, 17))  # fmt: skip


def excess(previous: date, day: date) -> Fraction:
    """r_t - rf_t with r_t = 0: minus the rate for the calendar days since the last session."""
    return 0 - RATE * (day - previous).days / DAY_COUNT


def sharpe(e1: Fraction, e2: Fraction, e3: Fraction, e4: Fraction, e5: Fraction) -> float | str:
    """5.7 Sharpe over five excess returns, with its zero-variance bound."""
    mean = (e1 + e2 + e3 + e4 + e5) / 5
    std = sqrt(((e1 - mean) ** 2 + (e2 - mean) ** 2 + (e3 - mean) ** 2 + (e4 - mean) ** 2
                + (e5 - mean) ** 2) / 4)  # fmt: skip
    epsilon = Fraction(1, 2) / C_NAV * sqrt(5 / 4)
    return ZERO_VARIANCE if std <= epsilon else round(float(mean) / std * sqrt(ANNUAL), 6)


c1, c2, c3, c4, c5 = excess(C0, C1), excess(C1, C2), excess(C2, C3), excess(C3, C4), excess(C4, C5)
c_mean = (c1 + c2 + c3 + c4 + c5) / 5
one_day = excess(C0, C1)  # the series with no weekend: five gaps of one day

# (d) NAV_0 100, then -10%, -10%, +5%, +5%, +10%, +2%; NAV_0 counts in the peak.
D0 = 100.0
D1 = D0 * 0.90
D2 = D1 * 0.90
D3 = D2 * 1.05
D4 = D3 * 1.05
D5 = D4 * 1.10
D6 = D5 * 1.02
d_mdd = min(D1 / max(D0, D1) - 1, D2 / max(D0, D1, D2) - 1, D3 / max(D0, D1, D2, D3) - 1,
            D4 / max(D0, D1, D2, D3, D4) - 1, D5 / max(D0, D1, D2, D3, D4, D5) - 1,
            D6 / max(D0, D1, D2, D3, D4, D5, D6) - 1)  # fmt: skip

# (e) turnover of one rebalance: half the weight moves + half the cash move, gross <= 1 here.
e_cash_into_four = (4 * abs(0.25 - 0)) / 2 + abs(0 - 1) / 2
e_two_into_one = (abs(0 - 0.5) + abs(0 - 0.5) + abs(1 - 0)) / 2 + abs(0 - 0) / 2
# The weights as prices moved them: A 0.5 x 1.10, B 0.5, over their sum.
drift_a, drift_b = 0.5 * 1.10 / (0.5 * 1.10 + 0.5), 0.5 / (0.5 * 1.10 + 0.5)
e_drift = (abs(0.5 - drift_a) + abs(0.5 - drift_b)) / 2
assert e_drift > 0, "an unchanged target still turns over what the drift moved"

# (f) the series starts at the first decision (day 10), its first return the session after.
F_DECISION, F_NEXT, F_THIRD, F_FOURTH = (date(2020, 1, 15), date(2020, 1, 16),
                                         date(2020, 1, 17), date(2020, 1, 20))  # fmt: skip


def row(part: str, metric: str, value: Any) -> dict[str, Any]:
    return {"part": part, "metric": metric,
            "value": round(value, 6) if isinstance(value, float) else value}  # fmt: skip


ROWS = (
    row("a", "calendar_days", A_DAYS),
    row("a", "cagr", a_cagr),
    row("a", "cagr_linear_wrong", a_linear),
    row("a", "volatility", a_vol),
    row("a", "annualisation", ANNUAL),
    row("a", "volatility_by_sessions_wrong", a_vol_sessions),
    row("b", "sharpe", b_sharpe),
    row("b", "volatility", b_std * sqrt(ANNUAL)),
    row("b", "volatility_label", f"under one year: {B_T} sessions"),
    row("b", "max_drawdown", min(0.0, 1.0 / 1.0 - 1)),
    row("b", "total_return", b_total),
    row("b", "cagr", UNDER),
    row("c", "excess_returns", [float(c1), float(c2), float(c3), float(c4), float(c5)]),
    row("c", "excess_mean", float(c_mean)),
    row("c", "sharpe", sharpe(c1, c2, c3, c4, c5)),
    row("c", "sharpe_label", "under one year: 5 sessions"),
    row("c", "sharpe_without_a_weekend", sharpe(one_day, one_day, one_day, one_day, one_day)),
    row("d", "max_drawdown", d_mdd),
    row("e", "turnover_cash_into_four", e_cash_into_four),
    row("e", "turnover_two_into_one", e_two_into_one),
    row("e", "turnover_drift_only", e_drift),
    row("f", "nav_0_session", F_DECISION.isoformat()),
    row("f", "first_return_session", F_NEXT.isoformat()),
    row("f", "cagr_days_counted_from", F_DECISION.isoformat()),
    row("f", "variant_returns_kept", [0.0, 0.0, 0.0]),
    row("f", "variant_return_sessions",
        [F_NEXT.isoformat(), F_THIRD.isoformat(), F_FOURTH.isoformat()]),
)  # fmt: skip

if __name__ == "__main__":
    print(*map("{0[part]} {0[metric]:<29} {0[value]}".format, ROWS), sep="\n")
