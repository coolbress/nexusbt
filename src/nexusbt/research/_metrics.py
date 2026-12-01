"""The metrics of a valuation series (5.7; T3.13c, #919): return, CAGR, volatility, Sharpe with
its standard error under independent returns, maximum drawdown and turnover.

Every sum is a left fold in the order given (5.3.10, rules 3 and 4): the series in date order,
and the weights of a rebalance in the caller's order, which is sorted `instrument_id`.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from itertools import pairwise

ANNUAL = 252  # the one annualisation of 5.7's volatility and Sharpe, in every market
YEAR_DAYS = 365.25  # a year of the CAGR row, in calendar days
ONE_YEAR = 365  # a span of fewer calendar days is under one year, the shortest calendar year
SE_MIN_RETURNS = 30  # PSR, and so the Sharpe's standard error, below this: "T < 30"


@dataclass(frozen=True, slots=True)
class Value:
    """A figure, or why there is none: 5.7 prints it "n/a ({reason})", never a bare NaN."""

    value: float | None
    reason: str | None = None


def _na(reason: str) -> Value:
    return Value(None, reason)


@dataclass(frozen=True, slots=True)
class Metrics:
    """The six metrics of a series from `first` to `last`, with its daily returns."""

    first: dt.date
    last: dt.date
    returns: tuple[float, ...]
    period_return: Value
    cagr: Value
    volatility: Value
    sharpe: Value
    sharpe_se: Value
    max_drawdown: Value
    turnover: Value  # per year; under one year the sum over the period

    @property
    def calendar_days(self) -> int:
        return (self.last - self.first).days

    @property
    def under_one_year(self) -> bool:
        return self.calendar_days < ONE_YEAR

    @property
    def label(self) -> str | None:
        """What the volatility and the Sharpe carry when the series spans under one year."""
        return f"under one year: {len(self.returns)} sessions" if self.under_one_year else None


def _sum(values: Iterable[float]) -> float:
    total = 0.0
    for x in values:  # not `sum`, which compensates from Python 3.12 on
        total += x
    return total


def excess_rate(dates: Sequence[dt.date], rate_bps: float, day_count: int) -> list[float]:
    """`rf_t` of each return at the constant `cash_rate_bps`: the annual rate over the calendar
    days since the previous valuation date."""
    return [rate_bps / 1e4 * (day - last).days / day_count for last, day in pairwise(dates)]


def turnover(before: Sequence[float], cash_before: float, after: Sequence[float],
             cash_after: float) -> float:  # fmt: skip
    """One rebalance (5.7): `before` the weights as prices moved them since the last one,
    `after` this one's target, one cell per instrument in both."""
    traded = _sum(abs(a - b) for b, a in zip(before, after, strict=True))
    gross = max(_sum(map(abs, before)), _sum(map(abs, after)), 1.0)
    return (0.5 * traded + 0.5 * abs(cash_after - cash_before)) / gross


def _drawdown(nav: Sequence[int]) -> float:
    """The lowest `NAV_t / peak - 1`, the first value, the initial funding, among the peaks."""
    peak, worst = nav[0], 0.0
    for value in nav:
        peak = max(peak, value)
        worst = min(worst, value / peak - 1)
    return worst


def _sharpe(excess: Sequence[float], valued: Sequence[int]) -> tuple[Value, Value]:
    """The annualised Sharpe of the excess returns, and its standard error from PSR's moments."""
    count = len(excess)
    # why PSR, and so the standard error, cannot be computed for a series this short (6.3)
    series = "T < 30" if count else "no return series"
    short = series if count < SE_MIN_RETURNS else None
    if count < 2:
        return _na("fewer than 2 returns"), _na(series)
    mean = _sum(excess) / count
    gaps = [x - mean for x in excess]
    squares = _sum(g * g for g in gaps)
    std = math.sqrt(squares / (count - 1))
    # the most the rounding of booked amounts alone can make: ½ minor unit over the lowest NAV
    if std <= 0.5 / min(valued) * math.sqrt(count / (count - 1)):  # each return's NAV_{t-1}
        return _na("zero variance"), _na(short or "zero variance")
    daily = mean / std
    sharpe = Value(daily * math.sqrt(ANNUAL))
    if short:
        return sharpe, _na(short)
    m2 = squares / count  # population moments, kurtosis raw (a normal one is 3)
    skew = _sum(g * g * g for g in gaps) / count / (m2 * math.sqrt(m2))
    kurtosis = _sum(g * g * g * g for g in gaps) / count / (m2 * m2)
    radicand = 1 - skew * daily + (kurtosis - 1) / 4 * daily * daily
    if radicand <= 0:
        return sharpe, _na("PSR denominator ≤ 0")
    return sharpe, Value(math.sqrt(ANNUAL) * math.sqrt(radicand / (count - 1)))


def metrics(dates: Sequence[dt.date], nav: Sequence[int], rf: Sequence[float],
            turnovers: Sequence[float], *, ruined: bool = False) -> Metrics:  # fmt: skip
    """`nav` the valuation series in minor units, its first the initial funding; `rf` one
    `rf_t` per session after it; `turnovers` one per rebalance; `ruined`, the sleeve was
    (5.6.7), so each figure that assumes positive wealth is "n/a (ruin)". A session after a
    NAV of 0 or less has no return, ruin or not, and enters no statistic (#919 Decisions, 6);
    `returns` holds the others, which the label counts (25). A NAV below 0 without ruin, a
    payable's, stops whatever the period (31). No external flows: those are a ledger's."""
    if not len(dates) == len(nav) == len(rf) + 1:
        raise AssertionError(f"{len(dates)} dates, {len(nav)} NAVs and {len(rf)} rates")
    if nav[0] <= 0:
        raise AssertionError(f"a series starts at its funding, above 0, not at {nav[0]}")
    if not ruined and min(nav) < 0:
        raise NotImplementedError("metrics of a value below 0 that is not ruin")
    sessions = zip(pairwise(nav), rf, strict=True)
    counted = [(value / last - 1, rate, last) for (last, value), rate in sessions if last > 0]
    returns = tuple(r for r, _, _ in counted)
    index = 1.0  # the time-weighted cumulative index I
    for r in returns:
        index *= 1 + r
    count = len(returns)
    days = (dates[-1] - dates[0]).days
    short = days < ONE_YEAR
    period = Value(index - 1) if days else _na("one valuation date")
    if ruined:
        cagr = _na("ruin")  # not the -100% the formula gives
    elif not days:
        cagr = _na("one valuation date")
    elif short:
        cagr = _na("under one year")
    else:
        cagr = Value(index ** (YEAR_DAYS / days) - 1)
    if count < 2:
        volatility = _na("fewer than 2 returns")
    else:
        mean = _sum(returns) / count
        squares = _sum((r - mean) * (r - mean) for r in returns)
        volatility = Value(math.sqrt(squares / (count - 1)) * math.sqrt(ANNUAL))
    sharpe, error = _sharpe([r - f for r, f, _ in counted], [v for _, _, v in counted])
    if ruined:
        sharpe, error, fall = _na("ruin"), _na("ruin"), _na("ruin")
    else:
        fall = Value(_drawdown(nav))
    traded = _sum(turnovers)
    per_year = Value(traded if short else traded / (days / YEAR_DAYS))
    return Metrics(dates[0], dates[-1], returns, period, cagr, volatility, sharpe, error,
                   fall, per_year)  # fmt: skip
