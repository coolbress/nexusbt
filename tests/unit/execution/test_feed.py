"""The runner's input half (#918): `Feed` gives each session's `SessionInputs` from a synthetic
package's `MarketView` (spec 4.8) and what the run has seen; each value is checked against
the package's rows or the loop's own results."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import numpy as np
import pytest

from nexusbt.accounting import AccountState
from nexusbt.contracts import MarketView, ResolvedActions
from nexusbt.data import CapabilityRequest, DataConfig, market_view, open_snapshot
from nexusbt.execution import SimConfig, step_session
from nexusbt.execution._feed import Feed
from nexusbt.testing.synth import make_snapshot

pytestmark = pytest.mark.unit
HALT = {"dataset": "tradability_daily", "instrument_id": "KR:T00002",
        "session_date": dt.date(2020, 1, 8), "halted_full_day": True}  # fmt: skip
EXIT = {"dataset": "delistings", "instrument_id": "KR:T00003",
        "exit_date": dt.date(2020, 2, 3), "exit_value_status": "observed"}  # fmt: skip


def _us(day: dt.date) -> int:
    return (dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC) - dt.datetime(
        1970, 1, 1, tzinfo=dt.UTC)) // dt.timedelta(microseconds=1)  # fmt: skip


def test_a_reference_close_is_the_last_valid_close() -> None:
    # One name in won: traded at 100 on the 6th, `no_trade` with a reference close of 101 on
    # the 7th, halted on the 8th. The loop values the 7th at 101 (a close above 0, 5.6.3 (6)),
    # so the 8th's last close is 101 from the 7th, not 100: the value does not jump back.
    # `past_prices` keeps the traded close only, NaN on the 7th.
    days = tuple(dt.date(2020, 1, d) for d in (6, 7, 8))
    view = MarketView(
        market="KR", snapshot_id="s", producer="p", currency="KRW", minor_unit=0,
        calendar=days, ts_open=tuple(dt.datetime(d.year, d.month, d.day, tzinfo=dt.UTC)
                                     for d in days),
        first=0, instruments=("X",), lot=np.ones(1, np.int64),
        open_price=np.array([[100.0], [np.nan], [np.nan]]),
        close_price=np.array([[100.0], [101.0], [np.nan]]),
        obs_status=np.array([[0], [1], [2]], np.int8), halted_full_day=None,
        actions=lambda ts: ResolvedActions({}),
    )  # fmt: skip
    feed, state = Feed(view), AccountState.start(1, 0)
    for t in (0, 1):
        feed.seen(step_session(state, feed.inputs(t, state), SimConfig()))
    eighth = feed.inputs(2, state)
    assert eighth.last_close is not None
    assert eighth.last_close_open_us is not None
    assert (eighth.last_close.tolist(), eighth.last_close_open_us.tolist()) == (
        [101.0], [_us(days[1])])  # fmt: skip
    assert [(n, c.tolist()) for n, _, c in eighth.past_prices][1][0] == 1
    assert np.isnan(eighth.past_prices[1][2][0])
    assert [n for n, _, _ in eighth.held_at_starts] == [0, 1, 2]  # no session before the 6th


def test_feed_gives_each_session_and_its_history(tmp_path: Path) -> None:
    root = make_snapshot(tmp_path, preset="small", markets=("KR",), n_kr=3,
                         start=dt.date(2020, 1, 1), end=dt.date(2020, 2, 28),
                         events=[HALT, EXIT])  # fmt: skip
    snapshot = open_snapshot(DataConfig(path=root),
                             required=CapabilityRequest(frozenset({"backtest"})))  # fmt: skip
    # 2020-01-06 to 2020-01-10: calendar positions 2 to 6; KR:T00002 halted on the 8th (4).
    view = market_view(snapshot, "KR", dt.date(2020, 1, 6), dt.date(2020, 1, 10))
    feed, state, config = Feed(view), AccountState.start(3, 30_000_000), SimConfig()
    seen, marks, states = [], [], [state]
    for t in range(2, 7):
        weight = np.full(3, 0.3) if t == 2 else None  # bought at the 7th's open, then held
        inputs = feed.inputs(t, state, weight)
        seen.append(inputs)
        result = step_session(state, inputs, config)
        feed.seen(result)
        state = result.state
        marks.append(result.mark)
        states.append(state)
    first, halted = seen[0], seen[2]
    # What the market gives, every session alike.
    assert (first.session, first.currency, first.minor_unit, first.instruments) == (
        2, "KRW", 0, view.instruments)  # fmt: skip
    assert (first.calendar, first.delistings) == (view.calendar, view.delistings)
    assert (first.snapshot_id, first.producer) == ("synth-0001", "nexusbt-synth")
    assert first.actions is not None
    assert first.before is not None
    assert (first.actions.ts_open, first.before.ts_open) == (view.ts_open[2], view.ts_open[1])
    assert halted.obs_status is not None
    assert halted.halted_full_day is not None
    assert (halted.obs_status.tolist()[1], bool(halted.halted_full_day[1])) == (2, True)
    # The history: the run's first session has none of its own, and each name's last close
    # is its last traded close before the run, with that session's start (5.6.3 (6)).
    assert (first.prev_mark, first.past_prices) == (None, ())
    assert view.close_before is not None
    assert view.close_before_session is not None
    assert first.last_close is not None
    assert first.last_close_open_us is not None
    assert first.last_close.tolist() == view.close_before.tolist()
    assert first.last_close_open_us.tolist() == [
        _us(view.calendar[t]) for t in view.close_before_session.tolist()]  # fmt: skip
    before_run = [(1, view.ts_open[1]), (2, view.ts_open[2])]  # the session before: holding 0
    assert [(n, ts) for n, ts, _ in first.held_at_starts] == before_run
    # On the 8th: KR:T00002's last close is the 7th's, with the 7th's start; the previous
    # session's valuation prices; every start so far with its holdings.
    assert halted.last_close is not None
    assert halted.last_close_open_us is not None
    assert halted.last_close[1] == view.close_price[1, 1]
    assert halted.last_close_open_us[1] == _us(dt.date(2020, 1, 7))
    assert halted.prev_mark is not None
    assert halted.prev_mark.tolist() == marks[1].tolist()
    assert [n for n, _, _ in halted.held_at_starts] == [1, 2, 3, 4]
    assert [q.tolist() for _, _, q in halted.held_at_starts] == [
        s.qty.tolist() for s in states[:1] + states[:3]]  # fmt: skip
    assert states[2].qty.tolist()[1:] != [0, 0]  # bought at the 7th's open
    assert [n for n, _, _ in halted.past_prices] == [2, 3]
    # The halted name is valued at its stale close on the 8th (5.6.3 (6)), and on the 9th
    # its last close is still the 7th's, the halt's NaN close not taken as one.
    assert marks[2][1] == view.close_price[1, 1]
    assert seen[3].last_close is not None
    assert seen[3].last_close[1] == view.close_price[1, 1]
    assert np.isnan(seen[3].past_prices[-1][2][1])
    # Sessions go in turn, each seen before the next, inside the view.
    with pytest.raises(AssertionError, match="out of turn"):
        feed.inputs(9, state)
    with pytest.raises(AssertionError, match="outside the view"):
        feed.inputs(7, state)
    again = Feed(view)
    again.inputs(2, AccountState.start(3, 0))
    with pytest.raises(AssertionError, match="out of turn"):
        again.inputs(3, AccountState.start(3, 0))
