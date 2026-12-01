"""`nx.backtest` (3.8; T3.13c, #919): here, the series its metrics read."""

from __future__ import annotations

import dataclasses
import datetime as dt

import numpy as np
import pyarrow as pa
import pytest

import nexusbt.contracts as c
from nexusbt.accounting import AccountState
from nexusbt.accounting._actions import add_row
from nexusbt.api._backtest import Series, series
from nexusbt.execution import SimConfig, SimResult, StepResult, simulate
from nexusbt_tds.actions import resolve

pytestmark = pytest.mark.unit

DAYS = tuple(dt.date(2024, 1, d) for d in (2, 3, 4, 5))


def market() -> c.MarketView:
    prices = np.full((len(DAYS), 1), 100.0)
    return c.MarketView(
        market="KR", snapshot_id="s", producer="p", currency="KRW", minor_unit=0,
        calendar=DAYS, ts_open=tuple(dt.datetime(2024, 1, d.day, tzinfo=dt.UTC) for d in DAYS),
        first=0, instruments=("X",), lot=np.ones(1, np.int64), open_price=prices,
        close_price=prices, obs_status=np.zeros((len(DAYS), 1), np.int8),
        halted_full_day=None, actions=lambda ts: c.ResolvedActions({}),
    )  # fmt: skip


def targets(decided: dict[dt.date, float]) -> c.TargetFrame:
    """X's final weight at each decision."""
    ids = [f"KR:{day:%Y%m%d}:KR_close" for day in decided]
    rows = [{"session_date": d, "instrument_id": "X", "final_weight": w}
            for d, w in decided.items()]  # fmt: skip
    schema = pa.schema([("session_date", pa.date32()), ("instrument_id", pa.string()),
                        ("final_weight", pa.float64())])  # fmt: skip
    return c.TargetFrame(pa.Table.from_pylist(rows, schema=schema), pa.table({"decision_id": ids}))


def held(qty: int, cash: int, receivable: int = 0, unknown: int = 0) -> StepResult:
    """A session that ends with `qty` X at 100, `cash`, a receivable of known amount and an
    entitlement that turns out `unknown`."""
    state = dataclasses.replace(AccountState.start(1, cash), qty=np.array([qty], np.int64))
    if receivable:
        state = add_row(state, "receivable", kind=0, instrument_idx=0, amount_minor=receivable,
                        pay_session=9, estimated=False, ts_known=0)  # fmt: skip
    if unknown:
        state = add_row(state, "entitlement", instrument_idx=0, qty=1, ts_terms_expected=-1,
                        amount_minor=unknown)  # fmt: skip
    value = cash + qty * 100 + receivable
    return StepResult(state, (), (), value, np.array([100.0]), None)


def run_of(*steps: StepResult) -> SimResult:
    return SimResult(steps[-1].state, tuple(range(len(steps))), steps, ("X",))


def test_series_starts_at_the_first_decision_and_counts_a_receivable_as_cash() -> None:
    # #919 Decisions, 4: NAV 1,000 as X 900, cash 50 and a receivable of 50, target X 90%:
    # nothing is traded, so turnover 0, not the 2.5% that leaving the receivable out gives
    run = run_of(held(0, 1000), held(0, 1000), held(9, 50, receivable=50), held(9, 100))
    decided = targets({DAYS[1]: 0.9, DAYS[2]: 0.9, DAYS[3]: 0.0})
    got = series(run, decided, market())
    assert got.dates == DAYS[1:]  # from the first decision: its NAV is the initial funding
    assert got.nav == (1000, 1000, 1000)
    # cash into X 90% is 0.9; then none; the last session's decision is not run
    assert got.turnovers == pytest.approx((0.9, 0.0))


def test_series_holds_what_an_unknown_amount_turned_out_to_be() -> None:
    # 5.6.9: the report series, `nav_economic`, holds it; the decision's V, and so the
    # weights, do not
    run = run_of(held(0, 1000), held(5, 500, unknown=300), held(5, 500, unknown=300))
    got = series(run, targets({DAYS[0]: 0.5, DAYS[1]: 0.5}), market())
    assert got.nav == (1000, 1300, 1300)
    assert got.turnovers == pytest.approx((0.5, 0.0))


def test_series_of_a_run_that_is_ruined_when_an_unknown_amount_turns_out_0() -> None:
    """G-134 (b)'s shape through `simulate`, with a dividend's amount in the place of the
    case's terminal amount, which the loop cannot wait for yet (T3.11): 100 X and no cash; a
    dividend of X, ex at session 1, whose amount is not out, and X leaves at session 2 worth
    nothing. At a value of 0 with that still owed the sleeve is not ruined; the amount, 0, is
    public by session 3's start, and then it is ruined. No turnover is taken at 0."""
    days = (*DAYS, dt.date(2024, 1, 8))
    opens = tuple(dt.datetime(2024, 1, d.day, tzinfo=dt.UTC) for d in days)
    early = opens[0] - dt.timedelta(days=30)
    dividend = {"event_id": "D", "instrument_id": "X", "kind": "cash_dividend",
                "ts_effective": opens[1], "ts_announced": early,
                "ts_terms_available": opens[3] - dt.timedelta(hours=1), "status": "effective",
                "revision_of": None, "cash_per_share": 0.0, "pay_date": days[3],
                "pay_date_status": None, "currency": None, "gross_or_net": None,
                "ratio_num": None, "ratio_den": None}  # fmt: skip
    gone = {"delisting_id": "L", "instrument_id": "X", "last_trading_date": days[1],
            "exit_date": days[2], "ref_date": days[1], "ref_price": 100.0,
            "exit_value_status": "observed", "ret_observed": -1.0, "pay_date": None,
            "handled_by_event_id": None}  # fmt: skip
    events = pa.Table.from_pylist([dividend])
    prices = np.full((len(days), 1), 100.0)
    view = dataclasses.replace(
        market(), calendar=days, ts_open=opens, open_price=prices, close_price=prices,
        obs_status=np.zeros((len(days), 1), np.int8), delistings=(gone,),
        actions=lambda ts: c.ResolvedActions(resolve(events, ts).chains),
    )  # fmt: skip
    decided = dataclasses.replace(
        targets(dict.fromkeys(days, 1.0)), coverage=pa.table(
            {"decision_id": [f"KR:{d:%Y%m%d}:KR_close" for d in days]})
    )  # fmt: skip
    shares = np.array([100], np.int64)
    start = dataclasses.replace(AccountState.start(1, 0), qty=shares, sellable_qty=shares)
    run = simulate(decided, view, SimConfig(), start, None)
    assert [s.state.ruined for s in run.steps] == [False, False, False, True, True]
    assert run.state.ruined_session == 3
    assert [s.value_minor for s in run.steps] == [10_000, 10_000, 0, 0, 0]
    got = series(run, decided, view)
    # sessions 0 and 1 rebalance X from 100% to 100%; at 0, and ruined, none is a rebalance
    assert got.turnovers == (0.0, 0.0)
    assert got.nav == (10_000, 10_000, 0, 0, 0)


def test_series_stops_at_a_value_below_0_with_a_holding() -> None:
    run = run_of(held(5, -600), held(5, -600))
    with pytest.raises(NotImplementedError, match="at a value of 0 or less"):
        series(run, targets({DAYS[0]: 0.5}), market())


def test_series_takes_no_turnover_for_a_ruined_or_an_empty_sleeve() -> None:
    # below 0 with nothing held, nothing is traded
    empty = run_of(held(0, -100), held(0, -100))
    assert series(empty, targets({DAYS[0]: 0.5}), market()).turnovers == ()
    # ruined: its decision is skipped, whatever its cells hold
    step = held(5, -600)
    gone = dataclasses.replace(step, state=dataclasses.replace(step.state, ruined=True))
    assert series(run_of(gone, gone), targets({DAYS[0]: 0.5}), market()).turnovers == ()


def test_series_is_empty_with_no_decision() -> None:
    assert series(run_of(held(0, 1000)), targets({}), market()) == Series((), (), ())
