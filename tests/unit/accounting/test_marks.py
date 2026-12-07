"""Spec 5.6.3 (6): the stale valuation price of a name without a close (T3.22a, #917). X in
won unless said; sessions Monday 1 to Wednesday 3 of 2020-01-06; every number is by hand."""

from __future__ import annotations

import dataclasses
import datetime as dt
from typing import Any

import numpy as np
import pyarrow as pa
import pytest

from nexusbt.accounting import AccountState, Event, FxView, Marks, Valuation, bridge, value
from nexusbt.accounting._delistings import held_path, settle
from nexusbt.accounting._marks import MarkStatus, micros, valuation_prices
from nexusbt.contracts import (
    ActionsAt,
    DecimalRatioPolicy,
    DelistingPolicy,
    ResolvedActions,
    SessionInputs,
    TerminalRule,
    UnknownInclusionPolicy,
)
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
    return step_session(state, inputs, SimConfig())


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
    # A cash merger has no price factor (4.6), and asks for none: held on a halted day, the 10
    # shares become their 1,100 of cash (5.6.12, #1084), nothing left to mark; not held, it
    # is no stop.
    rows = [event("M", "cash_merger", 1, None, cash_per_share=110.0)]
    merged = halted(holding(10), 1, rows, 100.0)
    assert (merged.state.qty.tolist(), merged.state.cash_minor, merged.value_minor) == (
        [0], 1_100, 1_100)  # fmt: skip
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


def test_a_split_waiting_for_its_ratio_keeps_only_the_factors_known() -> None:
    # #917 Decisions, 1: 100 shares at 10,000; a 2-for-1 ex Monday, its ratio out Wednesday;
    # 500 a new share ex Tuesday, factor 0.9. Halted all three days.
    paid = event("D", "cash_dividend", 2, 0.9, cash_per_share=500.0, pay_date=DAYS[5])
    rows = [split(ts_terms_available=OPEN[3]), paid]
    state, starts = holding(100), [(0, OPEN[0], np.array([100]))]
    past = ((0, np.array([10_000.0]), np.array([10_000.0])),)
    seen = []
    for day in (1, 2, 3):
        starts.append((day, OPEN[day], state.qty))
        none = np.array([NAN])
        inputs = SessionInputs(day, none, none, none, np.ones(1, np.int64), 0, None,
                               np.array([2], np.int8), actions=at(day, rows),
                               before=at(day - 1, rows), instruments=("X",),
                               prev_mark=np.array([10_000.0]), held_at_starts=tuple(starts),
                               past_prices=past, calendar=DAYS, currency="KRW",
                               after_the_fact=at(6, rows).actions,
                               last_close=np.array([10_000.0]),
                               last_close_open_us=np.array([micros(OPEN[0])]))  # fmt: skip
        result = step_session(state, inputs, SimConfig())
        state = result.state
        owed = int(state.receivable_amount_minor.sum())
        seen.append((int(state.qty[0]), result.mark.tolist()[0], owed, result.value_minor))
    assert seen == [(100, 10_000.0, 0, 1_000_000), (100, 9_000.0, 0, 900_000),
                    (200, 4_500.0, 100_000, 1_000_000)]  # fmt: skip


def liquidating(**more: Any) -> dict[str, Any]:
    """G-55's distribution: 15.10 a share of X last at 15.13, ex at session 2, paid at 6."""
    given = {"cash_per_share": 15.10, "pay_date": DAYS[6]} | more
    return event("D", "cash_dividend", 2, 1 - 15.10 / 15.13, **given)


def before_exit(rows: list[dict[str, Any]],
                **exit_value: Any) -> tuple[AccountState, SessionInputs, StepResult]:  # fmt: skip
    """10 shares of X in cents, last traded at 15.13 at session 1, no bar at session 2, out at
    session 3: the state at its start, its inputs, and session 2's result."""
    exit_row = {"delisting_id": "L", "instrument_id": "X", "last_trading_date": DAYS[1],
                "exit_date": DAYS[3], "ref_date": DAYS[1], "ref_price": 15.13,
                "pay_date": DAYS[6], "exit_value_status": "observed", "ret_observed": 0.0,
                "ret_observed_includes_distributions": True} | exit_value  # fmt: skip
    state, results = holding(10), []
    starts = [(0, OPEN[0], state.qty)]
    for day in (1, 2, 3):
        starts.append((day, OPEN[day], state.qty))
        bar = np.array([15.13 if day == 1 else NAN])
        last_open = np.array([micros(OPEN[min(day - 1, 1)])])
        inputs = SessionInputs(day, bar, bar, bar, np.ones(1, np.int64), 2,
                               actions=at(day, rows), before=at(day - 1, rows),
                               instruments=("X",), prev_mark=np.array([15.13]), calendar=DAYS,
                               currency="USD", held_at_starts=tuple(starts),
                               delistings=(exit_row,), after_the_fact=at(6, rows).actions,
                               last_close=np.array([15.13]),
                               last_close_open_us=last_open)  # fmt: skip
        if day < 3:
            results.append(step_session(state, inputs, SimConfig()))
            state = results[-1].state
    return state, inputs, results[-1]


def owed_by_kind(state: AccountState) -> dict[int, int]:
    kinds = state.receivable_kind.tolist()
    return dict(zip(kinds, state.receivable_amount_minor.tolist(), strict=True))


def left(rows: list[dict[str, Any]], **exit_value: Any) -> dict[int, int]:
    """What is owed after x, by the receivables' kind: 2 the distribution, 5 the terminal."""
    state, inputs, _ = before_exit(rows, **exit_value)
    return owed_by_kind(step_session(state, inputs, SimConfig()).state)


def test_exclusive_observed_has_no_distribution_factor() -> None:
    # Basis (b): 151.00 booked, and the terminal value 10 x 15.13 x (1 + 0) = 151.30; times
    # the distribution's factor it would be 0.30, the distribution taken off twice.
    exclusive = {"ret_observed_includes_distributions": False}
    assert left([liquidating()], **exclusive) == {2: 15_100, 5: 15_130}
    _, inputs, friday = before_exit([liquidating()], **exclusive)
    (row,) = inputs.delistings
    path, distributed = held_path(inputs, 0, row, DecimalRatioPolicy.EXCLUDE_INSTRUMENT)
    assert (distributed, path.booked, path.unit_factor) == (True, 151.00, 1.0)
    # `ref*`, which a policy value (c) is on, is the stale price of the session before x.
    assert 15.13 * path.unit_factor * path.cash_factor == friday.mark[0]
    assert friday.mark[0] == pytest.approx(0.03)
    _, inputs, _ = before_exit([liquidating(affects="none")], **exclusive)  # in neither (5.3.3)
    assert held_path(inputs, 0, row, DecimalRatioPolicy.EXCLUDE_INSTRUMENT)[0].cash_factor == 1.0


def test_an_inclusive_amount_below_what_was_booked_is_not_cut() -> None:
    # #917 Decisions, 4: 10 x 15.13 x (1 - 0.5) = 75.65, less the 151.00 booked: -75.35, from
    # cash at x, below 0. The account is 75.65, all cash once the 151.00 is paid at session 6.
    rows = [liquidating()]
    state, inputs, _ = before_exit(rows, ret_observed=-0.5, pay_date=None)
    seen = []
    for day in (3, 4, 5, 6):
        today = dataclasses.replace(inputs, session=day, actions=at(day, rows),
                                    before=at(day - 1, rows))  # fmt: skip
        result = step_session(state, today, SimConfig())
        state = result.state
        seen.append((state.cash_minor, owed_by_kind(state), result.value_minor))
    assert seen == [(-7_535, {2: 15_100}, 7_565)] * 3 + [(7_565, {}, 7_565)]
    with pytest.raises(NotImplementedError, match="a long holding's terminal amount"):
        left([liquidating()], ret_observed=-1.5)


def test_a_distribution_not_published_by_the_exit_stops() -> None:
    # #917 Decisions, 3, under (a) and (b) alike: nothing to subtract, and nothing chosen.
    unpublished = liquidating(cash_per_share=None, ts_terms_available=None)
    for included in (True, False):
        with pytest.raises(NotImplementedError, match="amount is not published by its terminal"):
            left([unpublished], ret_observed_includes_distributions=included)
    # Published at x's own start, it is booked there, (b), before the holding leaves, (d).
    assert left([liquidating(ts_terms_available=OPEN[3])]) == {2: 15_100, 5: 30}


def test_a_distribution_between_ref_date_and_the_last_trading_date_stops() -> None:
    # #917 Decisions, 5: `ref_price` from session 0, no close on the last trading date,
    # session 1, and 15.10 ex that day: computed, 151.00 + 151.30 = 302.30.
    early = event("D", "cash_dividend", 1, 0.002, cash_per_share=15.10, pay_date=DAYS[6])
    with pytest.raises(NotImplementedError, match="and by its last trading date"):
        left([early], ref_date=DAYS[0])


@pytest.mark.parametrize(("rows", "exit_value", "what"), [
    # (d) is T3.22's: neither reading is chosen.
    ([liquidating()], {"ret_observed_includes_distributions": None}, r"no inclusion flag: T3\.22"),
    # The ratio comes after the ex-date: what was booked may be on other shares.
    ([liquidating(), split(2, ts_terms_available=OPEN[3])], {}, "share event applied late"),
    # So too a split `ref_price` has already, at session 1, its ratio late as well.
    ([liquidating(), split(1, ts_terms_available=OPEN[3])], {}, "share event applied late"),
])  # fmt: skip
def test_a_distribution_before_the_exit_not_built_stops(rows: list[dict[str, Any]],
                                                        exit_value: dict[str, Any],
                                                        what: str) -> None:  # fmt: skip
    state, inputs, _ = before_exit([liquidating()])
    inputs = dataclasses.replace(inputs, actions=at(3, rows), before=at(2, rows),
                                 delistings=({**inputs.delistings[0], **exit_value},))  # fmt: skip
    (row,) = inputs.delistings
    rule = TerminalRule(DelistingPolicy.OBSERVED_THEN_POLICY, UnknownInclusionPolicy.CONSERVATIVE)
    with pytest.raises(NotImplementedError, match=what):
        settle(state, inputs, 0, row, rule, DecimalRatioPolicy.EXCLUDE_INSTRUMENT)


def consolidated(published: int, ratio_out: int, given_from: int = 0) -> tuple[int, int, int]:
    """1 share of X in cents, last at 1,000.00 at session 0, then halted: 100.00 ex at session
    1, published at session `published`; a 1-for-3 effective at session 2, its ratio out at
    session `ratio_out`, 2 on time. Cash, the receivable and the value after that session;
    `past_prices` from session `given_from` on."""
    paid = event("D", "cash_dividend", 1, 0.9, cash_per_share=100.0, pay_date=DAYS[6],
                 ts_terms_available=OPEN[published])  # fmt: skip
    rows = [paid, event("S", "reverse_split", 2, 3.0, ratio_num=1, ratio_den=3,
                        ts_terms_available=OPEN[ratio_out])]  # fmt: skip
    last, first_open = np.array([1_000.0]), np.array([micros(OPEN[0])])
    state, mark = holding(1), last
    starts, past = [(0, OPEN[0], state.qty)], [(0, last, last)]
    for day in range(1, ratio_out + 1):
        starts.append((day, OPEN[day], state.qty))
        none = np.array([NAN])
        inputs = SessionInputs(day, none, none, none, np.ones(1, np.int64), 2, None,
                               np.array([2], np.int8), actions=at(day, rows),
                               before=at(day - 1, rows), instruments=("X",), prev_mark=mark,
                               held_at_starts=tuple(starts), past_prices=tuple(past[given_from:]),
                               calendar=DAYS, currency="USD", after_the_fact=at(6, rows).actions,
                               last_close=last, last_close_open_us=first_open)  # fmt: skip
        result = step_session(state, inputs, SimConfig())
        state, mark = result.state, result.mark
        past.append((day, mark, none))
    owed = int(state.receivable_amount_minor.sum())
    return state.cash_minor, owed, result.value_minor


@pytest.mark.parametrize("ratio_out", [2, 3])  # on time, and applied late
def test_a_fraction_after_a_halt_takes_the_factors_known_at_this_start(ratio_out: int) -> None:
    # #917 Decisions, 7: a third of a new share at 1,000 x 0.9 / (1/3) is 900.00, and 100.00
    # owed; the session before priced X at 1,000.00, the amount not yet out.
    assert consolidated(published=2, ratio_out=ratio_out) == (90_000, 10_000, 100_000)
    # Decisions, 8: the amount still out when the fraction is paid: nothing is chosen.
    with pytest.raises(NotImplementedError, match="without a previous raw close"):
        consolidated(published=4, ratio_out=ratio_out)


def test_a_late_fraction_takes_the_last_close_from_before_the_run() -> None:
    # #984's note: `past_prices` from session 1 on, as in a run that starts there; the last
    # close, session 0's 1,000.00, is `last_close` alone, and the fraction is paid from it as
    # where the run holds it, not stopped.
    assert consolidated(published=2, ratio_out=3, given_from=1) == (90_000, 10_000, 100_000)


def test_value_takes_the_same_adjusted_price() -> None:
    # The as-of valuation: 20 shares at 50 after a 2-for-1 in a halt. A close of 0 is no
    # price; a close of the session valued is taken as it is; without the resolver, 100.
    both = np.array([micros(OPEN[0]), micros(OPEN[1])])
    closes = Marks(np.zeros(2, np.int32), np.array([100.0, 0.0]), both, 0, both,
                   at(1, [split()]), ("X",))  # fmt: skip
    assert value(holding(20), closes, FxView(), asof=OPEN[1]).decision_value == 1_000
    traded = dataclasses.replace(closes, price=np.array([100.0, 52.0]))
    assert value(holding(20), traded, FxView(), asof=OPEN[1]).decision_value == 1_040
    unread = dataclasses.replace(closes, actions=None)
    assert value(holding(20), unread, FxView(), asof=OPEN[1]).decision_value == 2_000
    with pytest.raises(AssertionError, match="a session started by `asof`"):
        value(holding(20), closes, FxView(), asof=OPEN[0])


def test_stale_marks_from_the_last_trading_date_to_the_exit() -> None:
    # G-121 (c), cents: A, B and C, one share each at 100.00; C has no bar from day 4 and
    # leaves on day 6 at 100.00 x (1 - 0.5). Sessions 3 to 6 are the case's days 3 to 6.
    ids = ("A", "B", "C")
    exit_row = {"delisting_id": "L", "instrument_id": "C", "last_trading_date": DAYS[3],
                "exit_date": DAYS[6], "ref_date": DAYS[3], "ref_price": 100.0,
                "exit_value_status": "observed", "ret_observed": -0.5}  # fmt: skip
    one = np.ones(3, np.int64)
    state = dataclasses.replace(AccountState.start(3, 0), qty=one, sellable_qty=one)
    results = []
    for day in (3, 4, 5, 6):
        bar = np.array([100.0, 100.0, 100.0 if day == 3 else NAN])
        last_open = np.full(3, micros(OPEN[min(day - 1, 3)]))
        inputs = SessionInputs(day, bar, bar, np.full(3, NAN), np.ones(3, np.int64), 2,
                               actions=at(day, []), before=at(day - 1, []), instruments=ids,
                               calendar=DAYS, delistings=(exit_row,),
                               last_close=np.full(3, 100.0),
                               last_close_open_us=last_open)  # fmt: skip
        results.append(step_session(state, inputs, SimConfig()))
        state = results[-1].state
        assert not np.isnan(results[-1].mark[state.qty != 0]).any()
    assert [r.value_minor for r in results] == [30_000, 30_000, 30_000, 25_000]
    assert [r.mark[2] for r in results[:3]] == [100.0] * 3
    # The day it leaves has a row that is not built: the bridge does not leave it out.
    assert [r.entries for r in results] == [(), (), (), (Event("terminal"),)]
    worth = Valuation(0, np.zeros(3, np.int64), 0, 0)
    with pytest.raises(NotImplementedError, match="the bridge rows of events: terminal"):
        bridge(worth, worth, results[-1].entries)


def test_a_distribution_without_the_holding_at_its_ex_date_stops() -> None:
    _, inputs, _ = before_exit([liquidating()])
    short = dataclasses.replace(inputs, held_at_starts=inputs.held_at_starts[:2])
    (row,) = inputs.delistings
    with pytest.raises(NotImplementedError, match="distribution's ex-date session"):
        held_path(short, 0, row, DecimalRatioPolicy.EXCLUDE_INSTRUMENT)
