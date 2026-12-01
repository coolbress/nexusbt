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
from nexusbt.execution import SimResult, StepResult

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


def test_series_is_empty_with_no_decision() -> None:
    assert series(run_of(held(0, 1000)), targets({}), market()) == Series((), (), ())
