"""G-110 by arithmetic only (spec 8.2, 5.7): Calmar, and Calmar with no drawdown.

Run it: `uv run python tests/golden/check/G-110.py` prints Calmar 2.001499 for (a) and
"n/a (no drawdown)" for (b). No loops, classes or engine imports
(`tests/golden/test_handcalc_self.py`).
"""

from datetime import date
from typing import Any

YEAR = 365  # 5.7: under one year is D < 365
START, MID, END = date(2019, 1, 2), date(2019, 7, 1), date(2020, 1, 2)
days = (END - START).days
assert days >= YEAR, "a whole year: the CAGR is a number, not n/a (under one year)"


def calmar(cagr: float, mdd: float) -> float | str:
    """5.7 Calmar: CAGR / abs(MDD); no drawdown is no number."""
    if mdd == 0:
        return "n/a (no drawdown)"
    return round(cagr / abs(mdd), 6)


# (a) 100, 90, 120. The CAGR is not rounded before it divides.
A0, A1, A2 = 100.0, 90.0, 120.0
a_cagr = (A2 / A0) ** (365.25 / days) - 1
a_mdd = min(A0 / A0 - 1, A1 / max(A0, A1) - 1, A2 / max(A0, A1, A2) - 1)
a_calmar = calmar(a_cagr, a_mdd)
assert a_calmar != round(round(a_cagr, 6) / abs(a_mdd), 6), "rounding the CAGR first differs"

# (b) 100, 105, 110: never below its peak.
B0, B1, B2 = 100.0, 105.0, 110.0
b_mdd = min(B0 / B0 - 1, B1 / max(B0, B1) - 1, B2 / max(B0, B1, B2) - 1)
b_calmar = calmar((B2 / B0) ** (365.25 / days) - 1, b_mdd)

# select="calmar" (6.3a): an n/a ranks below every finite value.
# The key is the rank alone, highest Calmar first; the parts' names never break a tie.
CALMAR = {"b": b_calmar, "a": a_calmar}


def rank(part: str) -> tuple[int, float]:
    value = CALMAR[part]
    return (1, 0.0) if isinstance(value, str) else (0, -value)


order = sorted(CALMAR, key=rank)
assert order != sorted(CALMAR, key=lambda part: -rank(part)[0]), "n/a first gives b, a"


def row(part: str, metric: str, value: Any) -> dict[str, Any]:
    return {"part": part, "metric": metric, "value": value}


ROWS = (
    row("a", "calendar_days", days),
    row("a", "cagr", round(a_cagr, 6)),
    row("a", "max_drawdown", round(a_mdd, 6)),
    row("a", "calmar", a_calmar),
    row("b", "max_drawdown", round(b_mdd, 6)),
    row("b", "calmar", b_calmar),
    row("select_calmar", "order", order),
)

if __name__ == "__main__":
    print("(a) Calmar", a_calmar)
    print("(b) Calmar", b_calmar)
    print("select='calmar' order", *order)
