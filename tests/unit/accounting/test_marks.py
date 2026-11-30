"""Spec 5.6.3 (6): the stale valuation price of a name without a close (T3.22a, #917). X in
won unless said; sessions Monday 1 to Wednesday 3 of 2020-01-06; every number is by hand."""

from __future__ import annotations

import dataclasses
import datetime as dt
from typing import Any

import numpy as np
import pyarrow as pa
import pytest

from nexusbt.accounting import AccountState
from nexusbt.accounting._marks import MarkStatus, micros, valuation_prices
from nexusbt.contracts import ActionsAt, CapabilityError, ResolvedActions, SessionInputs
from nexusbt.execution import SimConfig, StepResult, step_session
from nexusbt.execution import _orders as o
from nexusbt.execution._orders import Side
from nexusbt_tds.actions import resolve

pytestmark = pytest.mark.unit
NAN = float("nan")
DAYS = tuple(dt.date(2020, 1, d) for d in (3, 6, 7, 8, 9, 10, 13))
OPEN = tuple(dt.datetime(d.year, d.month, d.day, tzinfo=dt.UTC) for d in DAYS)  # 09:00 Seoul


def event(eid: str, kind: str, day: int, factor: float | None, **more: Any) -> dict[str, Any]:
    """A `corporate_actions` row of X effective at the open of session `day`, known well before."""
    known = dt.datetime(2019, 12, 20, 7, tzinfo=dt.UTC)
    return {"event_id": eid, "instrument_id": "X", "kind": kind, "ts_effective": OPEN[day],
            "ts_announced": known, "ts_terms_available": known, "status": "effective",
            "revision_of": None, "price_factor": factor, "affects": None,
            "cash_per_share": None, "pay_date": None,
            "ratio_num": None, "ratio_den": None} | more  # fmt: skip


def split(day: int = 1, **more: Any) -> dict[str, Any]:
    """A 2-for-1."""
    return event("S", "split", day, 0.5, **{"ratio_num": 2, "ratio_den": 1} | more)


def dividend(cash: float, factor: float, eid: str = "D") -> dict[str, Any]:
    """Ex at Monday's open, paid on Friday."""
    return event(eid, "cash_dividend", 1, factor, cash_per_share=cash, pay_date=DAYS[5])


def at(day: int, rows: list[dict[str, Any]]) -> ActionsAt:
    chains = resolve(pa.Table.from_pylist(rows), OPEN[day]).chains if rows else {}
    return ActionsAt(OPEN[day], ResolvedActions(chains))


def holding(qty: int, cash_minor: int = 0) -> AccountState:
    shares = np.array([qty])
    return dataclasses.replace(AccountState.start(1, cash_minor), qty=shares, sellable_qty=shares)


def halted(state: AccountState, day: int, rows: list[dict[str, Any]], last: float,
           since: int = 0, weight: float | None = None) -> StepResult:  # fmt: skip
    """Session `day` with no bar of X, its last close `last` at session `since`. `mark` is NaN:
    the loop computes the price."""
    none = np.array([NAN])
    target = None if weight is None else np.array([weight])
    inputs = SessionInputs(day, none, none, none, np.ones(1, np.int64), 0, target,
                           np.array([2], np.int8), actions=at(day, rows),
                           before=at(day - 1, rows), instruments=("X",),
                           prev_mark=np.array([last]), calendar=DAYS, currency="KRW",
                           last_close=np.array([last]),
                           last_close_open_us=np.array([micros(OPEN[since])]))  # fmt: skip
    return step_session(state, None, inputs, SimConfig())


def priced(rows: list[dict[str, Any]], day: int = 1, close: float = NAN, last: float = 100.0,
           since: int = 0, needed: bool = True) -> tuple[float, MarkStatus]:  # fmt: skip
    """X's price at session `day`, its last close `last` at session `since`."""
    mark, status = valuation_prices(np.array([close]), np.array([last]),
                                    np.array([micros(OPEN[since])]), at(day, rows), ("X",),
                                    np.array([needed]))  # fmt: skip
    return float(mark[0]), MarkStatus(int(status[0]))


def test_stale_adjusted_status() -> None:
    assert priced([], close=101.0) == (101.0, MarkStatus.TRADED)
    assert priced([]) == (100.0, MarkStatus.STALE)
    assert priced([split()]) == (50.0, MarkStatus.STALE_ADJUSTED)
    assert priced([split()], day=3) == (50.0, MarkStatus.STALE_ADJUSTED)  # once, not each day
    # A session with a close has it as it is, whatever took effect.
    assert priced([split()], close=52.0) == (52.0, MarkStatus.TRADED)
    # G-129: a close of 0 or below is no price. No close at all: no price.
    for close in (0.0, -1.0):
        assert priced([], close=close) == (100.0, MarkStatus.STALE)
    for last in (NAN, 0.0):
        mark, status = priced([split()], last=last)
        assert (np.isnan(mark), status) == (True, MarkStatus.NONE)
    # In no price: one the last close already has (ex at its own session or before), one not
    # yet effective, a cancelled one, one waiting for its terms (the holding waits too) and one
    # of `affects = none`.
    late = split(ts_terms_available=OPEN[3])
    assert priced([split()], day=2, since=1) == (100.0, MarkStatus.STALE)
    for rows in ([split(0)], [split(2)], [late], [split(status="cancelled")],
                 [split(affects="none")]):  # fmt: skip
        assert priced(rows) == (100.0, MarkStatus.STALE)
    assert priced([late], day=3) == (50.0, MarkStatus.STALE_ADJUSTED)  # its terms out


def test_a_stale_price_without_a_price_factor_stops_where_needed() -> None:
    rows = [split(price_factor=None)]  # `factor_method = unavailable` (4.6): no hidden 1.0
    with pytest.raises(NotImplementedError, match=r"whose price factor is None: 4\.6, T3\.11"):
        priced(rows)
    mark, _ = priced(rows, needed=False)
    assert np.isnan(mark)
    with pytest.raises(NotImplementedError, match="whose price factor is None"):
        halted(holding(10), 1, rows, 100.0)  # held
    with pytest.raises(NotImplementedError, match="whose price factor is None"):
        halted(holding(0), 1, rows, 100.0, weight=0.5)  # in the target
    assert halted(holding(0), 1, rows, 100.0).value_minor == 0


def test_the_loops_own_stops_come_before_the_missing_factor() -> None:
    # A cash merger has no price factor (4.6): held, it is #916's E18; not held, it is no stop.
    rows = [event("M", "cash_merger", 1, None, cash_per_share=110.0)]
    with pytest.raises(CapabilityError, match="a held cash merger"):
        halted(holding(10), 1, rows, 100.0)
    ordered = o.add(holding(0), instrument_idx=0, side=Side.BUY, requested_qty=5,
                    decision_price=100.0, eligible_from_session=1)  # fmt: skip
    result = halted(ordered, 1, rows, 100.0)
    assert [(e.kind, e.reason) for _, e in result.events] == [("CANCELLED", "merged")]
    assert result.mark_status is not None
    assert result.mark_status.tolist() == [MarkStatus.NONE]


def test_two_events_of_one_halted_day_multiply_in_any_order() -> None:
    # 10 shares at 100, a 2-for-1 and 10 a share, per share before the split (TDS 5.11), both
    # ex Monday: 100 x 0.5 x 0.9 = 45, on 20 shares 900, and 100 owed.
    for ids in (("A", "B"), ("B", "A")):
        rows = [split(event_id=ids[0]), dividend(10.0, 0.9, ids[1])]
        result = halted(holding(10), 1, rows, 100.0)
        assert (result.mark.tolist(), result.state.qty.tolist()) == ([45.0], [20])
        assert result.state.receivable_amount_minor.tolist() == [100]
        assert result.value_minor == 1_000


def test_an_ex_date_inside_a_halt_is_not_counted_twice() -> None:
    # #915's note: 100 shares, 10,000, 500 ex while halted: 9,500, 50,000 owed, 1,000,000 in
    # all, not 1,050,000; the same the next halted day.
    rows = [dividend(500.0, 0.95)]
    monday = halted(holding(100), 1, rows, 10_000.0)
    tuesday = halted(monday.state, 2, rows, 10_000.0)
    for result in (monday, tuesday):
        assert (result.mark.tolist(), result.value_minor) == ([9_500.0], 1_000_000)
        assert result.state.receivable_amount_minor.tolist() == [50_000]


def test_decision_value_uses_adjusted_mark() -> None:
    # G-54 (iv)'s day: cash 1,000 and, after a 2-for-1 in a halt, 20 shares at 50: V = 2,000.
    # A weight of 0.75 is 30 shares at 50, so 10 are bought; on the old 100, V would be 3,000.
    result = halted(holding(10, 1_000), 1, [split()], 100.0, weight=0.75)
    assert (result.value_minor, result.mark.tolist()) == (2_000, [50.0])
    assert result.state.order_requested_qty.tolist() == [10]
    assert result.state.order_decision_price.tolist() == [50.0]
    assert result.mark_status is not None
    assert result.mark_status.tolist() == [MarkStatus.STALE_ADJUSTED]
