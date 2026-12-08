"""G-77 (b) by arithmetic only (spec 8.2, 5.6.3 (0), 5.7): a cash-rate series, three sessions.

Run it: `uv run python tests/golden/check/G-77b.py` prints one line per value, the interest
3,288 won on 2024-01-08 and its excess return 0.0000000329 among them. No loops, classes or
engine imports (`tests/golden/test_handcalc_self.py`).
"""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

DAY_COUNT = 365  # the KR pack's `day_count`
CASH = 10_000_000  # won, minor unit 1
S1, S2, S3 = date(2024, 1, 4), date(2024, 1, 5), date(2024, 1, 8)
RATE = {S1: 0, S2: 400, S3: 200}  # bps a year, the `cash_rate` row of each session


def interest(cash: int, rate_bps: int, days: int) -> int:
    """5.6.3 (0): cash x rate/1e4 x days/day_count, booked once, half_up to 1 won (5.6.1)."""
    exact = Decimal(cash) * rate_bps / 10_000 * days / DAY_COUNT
    return int(exact.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def rf(rate_bps: int, days: int) -> float:
    """5.7: the same row's rate as a daily rate, not rounded."""
    return rate_bps / 10_000 * days / DAY_COUNT


# S1 is the run's first session: no accrual; NAV_0 at inception.
nav1 = CASH
# S2 reads row S1 (t-1).
days2 = (S2 - S1).days
i2 = interest(nav1, RATE[S1], days2)
nav2 = nav1 + i2
r2, rf2 = nav2 / nav1 - 1, rf(RATE[S1], days2)
# S3 reads row S2 (t-1); row S3's 200 bps is not read in this run.
days3 = (S3 - S2).days
i3 = interest(nav2, RATE[S2], days3)
nav3 = nav2 + i3
r3, rf3 = nav3 / nav2 - 1, rf(RATE[S2], days3)
assert i3 != interest(nav2, RATE[S3], days3), "the row of t, not t-1, would give another amount"


def row(session: date, metric: str, value: Any) -> dict[str, Any]:
    return {"session": session.isoformat(), "metric": metric, "value": value}


ROWS = (
    row(S1, "interest", 0),
    row(S1, "nav", nav1),
    row(S2, "rate_bps_read", RATE[S1]),
    row(S2, "days", days2),
    row(S2, "interest", i2),
    row(S2, "nav", nav2),
    row(S2, "return", round(r2, 10)),
    row(S2, "rf", round(rf2, 10)),
    row(S2, "excess", round(r2 - rf2, 10)),
    row(S3, "rate_bps_read", RATE[S2]),
    row(S3, "days", days3),
    row(S3, "interest", i3),
    row(S3, "nav", nav3),
    row(S3, "return", round(r3, 10)),
    row(S3, "rf", round(rf3, 10)),
    row(S3, "excess", round(r3 - rf3, 10)),
)

if __name__ == "__main__":
    print(*map("{0[session]} {0[metric]:<13} {0[value]}".format, ROWS), sep="\n")
