"""G-62 by arithmetic only (spec 8.2, 5.7): benchmark alignment.

Run it: `uv run python tests/golden/check/G-62.py` prints one line per value, tracking error
0.112250 and IR 11.224972 among them. No loops, classes or engine imports
(`tests/golden/test_handcalc_self.py`).
"""

from math import sqrt
from typing import Any

ANNUAL = 252  # 5.7: the tracking error is annualised as volatility is
K, WEIGHT = 1_000_000, 1

# The benchmark is read on the portfolio's own dates; inception (the first value) is d0.
DATES = ["d0", "d1", "d2"]
INDEX = {"d0": 1000.0, "d1": 1010.0, "d2": 999.9}
NAV = {"d0": 1_000_000.0, "d1": 1_020_000.0, "d2": 1_009_800.0}
assert sorted(INDEX) == sorted(NAV) == DATES, "one date set for both series"

bench_d0 = WEIGHT * K * INDEX["d0"] / INDEX["d0"]
bench_d1 = WEIGHT * K * INDEX["d1"] / INDEX["d0"]
bench_d2 = WEIGHT * K * INDEX["d2"] / INDEX["d0"]
assert bench_d0 == NAV["d0"], "both start at K at inception"

# The first return of both is on d1, the next valuation day.
rb1, rb2 = bench_d1 / bench_d0 - 1, bench_d2 / bench_d1 - 1
rp1, rp2 = NAV["d1"] / NAV["d0"] - 1, NAV["d2"] / NAV["d1"] - 1
e1, e2 = rp1 - rb1, rp2 - rb2
mean = (e1 + e2) / 2
tracking_error = sqrt(((e1 - mean) ** 2 + (e2 - mean) ** 2) / (2 - 1)) * sqrt(ANNUAL)
information_ratio = mean * ANNUAL / tracking_error


def row(metric: str, value: Any) -> dict[str, Any]:
    return {"metric": metric, "value": value}


ROWS = (
    row("date_set", DATES),
    row("first_return_date", DATES[1]),
    row("benchmark_d0", round(bench_d0)),
    row("benchmark_d1", round(bench_d1)),
    row("benchmark_d2", round(bench_d2)),
    row("benchmark_return_d1", round(rb1, 6)),
    row("benchmark_return_d2", round(rb2, 6)),
    row("excess_d1", round(e1, 6)),
    row("excess_d2", round(e2, 6)),
    row("tracking_error", round(tracking_error, 6)),
    row("information_ratio", round(information_ratio, 6)),
)

if __name__ == "__main__":
    print(*map("{0[metric]:<20} {0[value]}".format, ROWS), sep="\n")
