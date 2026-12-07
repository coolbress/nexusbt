"""The six metrics of 5.7 (T3.13c, #919). Expected numbers are literals worked by hand."""

from __future__ import annotations

import dataclasses
import datetime as dt
import math
from collections.abc import Sequence
from itertools import accumulate

import numpy as np
import pytest

from nexusbt.accounting import AccountState
from nexusbt.accounting._actions import add_row
from nexusbt.contracts import ActionsAt, ResolvedActions, SessionInputs
from nexusbt.execution import SimConfig, StepResult, step_session
from nexusbt.research._metrics import Metrics, excess_rate, metrics, turnover

pytestmark = pytest.mark.unit

NAV_0 = 10**12  # large, so that rounding a NAV to a minor unit does not move a return
MONDAY = dt.date(2024, 1, 1)


def days(count: int, apart: int = 1) -> list[dt.date]:
    return [MONDAY + dt.timedelta(apart * t) for t in range(count)]


def series(returns: Sequence[float], turnovers: Sequence[float] = (), apart: int = 1) -> Metrics:
    """The metrics of the NAVs that `returns` make from `NAV_0`, at a cash rate of 0."""
    nav = list(accumulate(returns, lambda v, r: round(v * (1 + r)), initial=NAV_0))
    return metrics(days(len(nav), apart), nav, [0.0] * len(returns), turnovers)


def test_cagr_sharpe_mdd_turnover_known_values() -> None:
    two_years = [dt.date(2019, 12, 30), dt.date(2021, 12, 30)]  # 731 days
    grown = metrics(two_years, [10_000, 12_100], [0.0], [1.0, 0.5])
    assert grown.calendar_days == 731
    assert grown.cagr.value == pytest.approx(0.099928, abs=5e-7)  # not the linear 10.5%
    assert grown.period_return.value == pytest.approx(0.21)
    assert grown.turnover.value == pytest.approx(1.5 / (731 / 365.25))  # per year
    assert grown.label is None

    short = metrics([dt.date(2024, 1, 2), dt.date(2024, 7, 1)], [10_000, 10_400], [0.0], [])
    assert (short.calendar_days, short.cagr.reason) == (181, "under one year")
    assert short.cagr.value is None
    assert short.period_return.value == pytest.approx(0.04)

    # mean 0.025/3, squared gaps 3.1666667e-4 over 2: 0.00833333 / 0.01258306 x sqrt(252)
    three = series([0.01, -0.005, 0.02])
    assert three.sharpe.value == pytest.approx(10.513150, abs=5e-6)
    assert three.max_drawdown.value == pytest.approx(-0.005)

    # D = 364 is under one year, D = 365 is not
    for apart, reason in ((364, "under one year"), (365, None)):
        edge = metrics(days(2, apart), [10_000, 10_400], [0.0], [1.5])
        assert edge.cagr.reason == reason
        assert edge.under_one_year is (reason is not None)
    assert edge.cagr.value == pytest.approx(1.04 ** (365.25 / 365) - 1)

    # rf_t is the annual rate over the calendar days since the previous session
    friday = [dt.date(2024, 1, 12), dt.date(2024, 1, 15), dt.date(2024, 1, 16)]
    assert excess_rate(friday, 365, 365) == pytest.approx([0.0003, 0.0001])

    # the Sharpe is of r_t - rf_t: a flat NAV at 365 bp with a weekend inside (G-119 (c))
    week = [dt.date(2024, 1, d) for d in (10, 11, 12, 15, 16, 17)]
    flat = metrics(week, [1_000_000] * 6, excess_rate(week, 365, 365), [])
    assert flat.sharpe.value == pytest.approx(-24.847535, abs=5e-6)

    # excess returns that are the rounding of booked interest alone are zero variance, where
    # the plain ratio would be 3.63 (G-124 (b)'s numbers; booking the interest is T4.19's)
    booked = [dt.date(2024, 1, d) for d in (8, 9, 10, 11, 12, 15)]
    paid = [100_000_000, 100_009_589, 100_019_179, 100_028_770, 100_038_362, 100_067_140]
    rounding = metrics(booked, paid, excess_rate(booked, 350, 365), [])
    assert rounding.sharpe.reason == "zero variance"


def test_cagr_from_twr_index_equals_nav_ratio_without_flows() -> None:
    nav = [1_000_000, 1_031_250, 987_654, 1_200_001, 1_100_000, 1_333_333]
    when = days(len(nav), apart=100)  # 500 days
    got = metrics(when, nav, [0.0] * 5, [])
    ratio = nav[-1] / nav[0]
    assert got.period_return.value == pytest.approx(ratio - 1, rel=1e-12)
    assert got.cagr.value == pytest.approx(ratio ** (365.25 / 500) - 1, rel=1e-12)


def test_turnover_long_only_unchanged() -> None:
    """Long only, the gross exposure never passes 1: half the weights' changes, cash included."""
    assert turnover([0, 0, 0, 0], 1.0, [0.25] * 4, 0.0) == 1.0  # all cash into four names
    assert turnover([0.5, 0.5, 0], 0.0, [0, 0, 1.0], 0.0) == 1.0  # A and B into C
    drifted = [0.55 / 1.05, 0.5 / 1.05]  # A rose 10% since a rebalance to 50 / 50
    assert turnover(drifted, 0.0, [0.5, 0.5], 0.0) == pytest.approx(0.02381, abs=5e-6)
    assert turnover([0.4], 0.6, [0.2], 0.8) == pytest.approx(0.2)  # not divided by 0.4
    assert turnover([0.5, 0.5], 0.0, [0.5, 0.5], 0.0) == 0.0
    # a long-short book of gross 2 is divided by it
    assert turnover([1.0, -1.0], 1.0, [0.0, 0.0], 1.0) == pytest.approx(0.5)
    assert turnover([0.0, 0.0], 1.0, [1.0, -1.0], 1.0) == pytest.approx(0.5)
    # a sum under one year is not stretched to a year (1.5 over 181 days is not 3.0 a year)
    half = metrics(days(2, apart=181), [100, 100], [0.0], [1.0, 0.1, 0.1, 0.1, 0.1, 0.1])
    assert half.turnover.value == pytest.approx(1.5)


def test_volatility_is_not_the_factor() -> None:
    """The sample standard deviation x sqrt(252), not the factor's population one (3.4)."""
    # 247 returns: 123 pairs of +-1% and one 0, so mean 0 and sample deviation 1%
    got = series([0.01, -0.01] * 123 + [0.0])
    assert len(got.returns) == 247
    assert got.volatility.value == pytest.approx(0.158745, abs=5e-7)
    assert got.volatility.value != pytest.approx(0.158423, abs=5e-5)  # ddof = 0
    assert got.label == "under one year: 247 sessions"


def test_mdd_zero_without_drawdown() -> None:
    rising = metrics(days(4), [100, 100, 101, 103], [0.0] * 3, [])
    assert rising.max_drawdown.value == 0.0
    assert metrics(days(1), [100], [], []).max_drawdown.value == 0.0


def test_sharpe_standard_error_under_independent_returns() -> None:
    # 30 returns of +1% and 10 of -1%: skew -1.154701, raw kurtosis 7/3, daily Sharpe^2 0.325;
    # radicand 1 + 0.658281 + 0.108333 = 1.766614; sqrt(252) x sqrt(1.766614 / 39)
    got = series([0.01, 0.01, 0.01, -0.01] * 10)
    assert got.sharpe.value == pytest.approx(9.049860, abs=5e-6)
    assert got.sharpe_se.value == pytest.approx(3.378616, abs=5e-6)

    below = series([0.01, 0.01, 0.01, -0.01] * 7 + [0.01])  # 29
    assert below.sharpe.value is not None
    assert (below.sharpe_se.value, below.sharpe_se.reason) == (None, "T < 30")
    assert series([0.01, 0.01, 0.01, -0.01] * 7 + [0.01, -0.01]).sharpe_se.value is not None  # 30

    flat = series([0.0] * 30)
    assert (flat.sharpe.reason, flat.sharpe_se.reason) == ("zero variance",) * 2
    assert (series([0.0] * 5).sharpe_se.reason, series([]).sharpe_se.reason) == (
        "T < 30",
        "no return series",
    )


def held_a_hundred() -> AccountState:
    """100 shares of A and no cash."""
    shares = np.array([100])
    return dataclasses.replace(AccountState.start(1, 0), qty=shares, sellable_qty=shares)


def session_of_a(t: int, state: AccountState) -> StepResult:
    """Session `t` of A at 10.00, in hundredths, which leaves at session 2 worth nothing
    (`ret_observed` -1, no pay date)."""
    row = {"delisting_id": "L", "instrument_id": "A", "last_trading_date": days(3)[1],
           "exit_date": days(3)[2], "ref_date": days(3)[1], "ref_price": 10.0,
           "exit_value_status": "observed", "ret_observed": -1.0,
           "handled_by_event_id": None}  # fmt: skip
    opens = [dt.datetime(2024, 1, 1 + n, tzinfo=dt.UTC) for n in range(5)]
    now, before = (ActionsAt(opens[n], ResolvedActions({})) for n in (t, t - 1))
    bar = np.array([10.0])
    inputs = SessionInputs(t, bar, bar, bar, np.ones(1, np.int64), 2, None, actions=now,
                           before=before, instruments=("A",), prev_mark=bar,
                           calendar=tuple(days(5)), currency="KRW", delistings=(row,))  # fmt: skip
    return step_session(state, inputs, SimConfig())


def test_long_only_total_loss_is_ruin() -> None:
    """G-134: a long-only sleeve that reaches 0 with nothing owed to it is ruined too."""
    # (a) 100 A bought at 10.00 and no cash, A delisted at 0
    held = session_of_a(1, held_a_hundred())
    gone = session_of_a(2, held.state)
    assert (held.value_minor, held.state.ruined) == (100_000, False)
    assert (gone.value_minor, gone.state.ruined, gone.state.ruined_session) == (0, True, 2)
    got = metrics(days(5, apart=100), [100_000, 100_000, 0, 0, 0], [0.0] * 4, [], ruined=True)
    figures = (got.cagr, got.sharpe, got.sharpe_se, got.max_drawdown)
    assert [(f.value, f.reason) for f in figures] == [(None, "ruin")] * 4  # no CAGR of -100%
    # (c) the ruin session's return is -100%; the two after it, from 0, have none
    assert got.returns == (0.0, -1.0)
    assert got.period_return.value == -1.0
    assert got.volatility.value == pytest.approx((0.5**0.5) * 252**0.5)  # of those two
    under = metrics(days(5), [100_000, 100_000, 0, 0, 0], [0.0] * 4, [], ruined=True)
    assert (under.cagr.reason, under.label) == ("ruin", "under one year: 2 sessions")

    # (b) with an amount still unknown the sleeve is not ruined, and one owed nothing is. The
    # case's terminal amount published later runs in `test_delisting_thin.py`; a dividend's,
    # published through `simulate` and then ruin, is in `tests/unit/api/test_backtest.py`
    waiting = add_row(AccountState.start(1, 0), "entitlement", instrument_idx=0, qty=100,
                      ts_terms_expected=-1, amount_minor=0)  # fmt: skip
    bar = np.array([10.0])
    plain = SessionInputs(3, bar, bar, bar, np.ones(1, np.int64), 2, None)  # no event read
    assert step_session(waiting, plain, SimConfig()).state.ruined is False
    assert step_session(AccountState.start(1, 0), plain, SimConfig()).state.ruined is True


def test_a_nav_of_zero_without_ruin_has_no_return_after_it() -> None:
    """#919 Decisions, 6 and 25: all in A, its amount never in the data. The series is
    computed as it is, without the returns from 0."""
    got = metrics(days(6), [100_000, 101_000, 0, 0, 0, 0], [0.0] * 5, [])
    assert list(got.returns) == pytest.approx([0.01, -1.0])
    assert (got.period_return.value, got.max_drawdown.value) == (-1.0, -1.0)
    assert got.label == "under one year: 2 sessions"  # five sessions, two with a return
    assert got.sharpe.value == pytest.approx(-0.495 / math.sqrt(0.51005) * math.sqrt(252))
    longer = metrics(days(3, apart=365), [100_000, 0, 0], [0.0] * 2, [])
    assert longer.cagr.value == -1.0
    assert (longer.volatility.reason, longer.sharpe.reason) == ("fewer than 2 returns",) * 2


@pytest.mark.parametrize("apart", [100, 365])  # under one year, and over it
def test_a_nav_below_0_without_ruin_stops_whatever_the_period(apart: int) -> None:
    """#919 Decisions, 31: 100,000, then a payable larger than everything else."""
    with pytest.raises(NotImplementedError, match="of a value below 0 that is not ruin"):
        metrics(days(3, apart), [100_000, -50_000, 20_000], [0.0] * 2, [])
    gone = metrics(days(3, apart), [100_000, -50_000, -50_000], [0.0] * 2, [], ruined=True)
    assert gone.cagr.reason == "ruin"  # a ruined series is 5.6.7's, as before
