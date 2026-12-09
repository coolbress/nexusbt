"""The runner's input half (#918): `Feed` gives each session's `SessionInputs` from a synthetic
package's `MarketView` (spec 4.8) and what the run has seen; each value is checked against
the package's rows or the loop's own results."""

from __future__ import annotations

import dataclasses
import datetime as dt
import math
from pathlib import Path

import numpy as np
import pyarrow as pa
import pytest

from nexusbt.accounting import AccountState
from nexusbt.contracts import MarketView, PriceLimits, ResolvedActions
from nexusbt.data import CapabilityRequest, DataConfig, market_view, open_snapshot
from nexusbt.execution import SimConfig, step_session
from nexusbt.execution import _orders as o
from nexusbt.execution._feed import Feed
from nexusbt.execution._loop import StepResult
from nexusbt.testing.synth import make_snapshot
from nexusbt_tds.actions import resolve

pytestmark = pytest.mark.unit
HALT = {"dataset": "tradability_daily", "instrument_id": "KR:T00002",
        "session_date": dt.date(2020, 1, 8), "halted_full_day": True}  # fmt: skip
EXIT = {"dataset": "delistings", "instrument_id": "KR:T00003",
        "exit_date": dt.date(2020, 2, 3), "exit_value_status": "observed"}  # fmt: skip


def _us(day: dt.date) -> int:
    return (dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC) - dt.datetime(
        1970, 1, 1, tzinfo=dt.UTC)) // dt.timedelta(microseconds=1)  # fmt: skip


DAYS = tuple(dt.date(2020, 1, d) for d in (6, 7, 8, 9, 10))  # Monday to Friday
OPENS = tuple(dt.datetime(d.year, d.month, d.day, tzinfo=dt.UTC) for d in DAYS)
#: A 1-for-3 consolidation of X effective Thursday, first known Thursday afternoon: the loop
#: applies it late, at Friday's start (5.3.3a (6)).
LATE = {"event_id": "R", "instrument_id": "X", "kind": "reverse_split", "ex_date": DAYS[3],
        "ts_effective": OPENS[3], "ts_announced": OPENS[3] + dt.timedelta(hours=7),
        "ratio_num": 1, "ratio_den": 3, "ratio_new_per_old": 1 / 3, "price_factor": 3.0,
        "share_factor": 1 / 3, "affects": "split_and_total", "factor_method": "ratio",
        "pay_date_status": "not_applicable", "status": "effective"}  # fmt: skip


def _one_name(closes: list[float], status: list[int], rows: list[dict[str, object]]) -> Feed:
    """X alone, in won, over `DAYS`, with `rows` its corporate actions."""
    table = pa.Table.from_pylist(rows) if rows else None
    view = MarketView(
        market="KR", snapshot_id="s", producer="p", currency="KRW", minor_unit=0,
        calendar=DAYS, ts_open=OPENS, first=0, instruments=("X",), lot=np.ones(1, np.int64),
        open_price=np.array([[c] for c in closes]), close_price=np.array([[c] for c in closes]),
        obs_status=np.array([[s] for s in status], np.int8), halted_full_day=None,
        actions=lambda ts: ResolvedActions({} if table is None else resolve(table, ts).chains),
    )  # fmt: skip
    return Feed(view)


def test_a_reference_close_is_the_last_valid_close() -> None:
    # #918 Decisions, 6: 100 shares of X; Monday traded at 100, Tuesday `no_trade` with a
    # reference close of 101 (valued at 101), Wednesday to Friday halted. Wednesday's stale
    # price starts from 101, and so does the fraction of the consolidation applied late at
    # Friday's start: 100 shares are 33 and 1 old share over, paid at 101, not 100.
    nan = np.nan
    feed = _one_name([100.0, 101.0, nan, nan, nan], [0, 1, 2, 2, 2], [LATE])
    state = dataclasses.replace(AccountState.start(1, 0), qty=np.array([100]),
                                sellable_qty=np.array([100]))  # fmt: skip
    results = []
    for t in range(5):
        inputs = feed.inputs(t, state)
        result = step_session(state, inputs, SimConfig())
        feed.seen(result)
        results.append((inputs, result))
        state = result.state
    wednesday, _ = results[2]
    assert wednesday.last_close is not None
    assert wednesday.last_close_open_us is not None
    assert (wednesday.last_close.tolist(), wednesday.last_close_open_us.tolist()) == (
        [101.0], [_us(DAYS[1])])  # fmt: skip
    assert [(n, c.tolist()) for n, _, c in wednesday.past_prices] == [(0, [100.0]), (1, [101.0])]
    assert [n for n, _, _ in wednesday.held_at_starts] == [0, 1, 2]  # none before Monday
    assert [r.mark.tolist() for _, r in results[:4]] == [[100.0], [101.0], [101.0], [101.0]]
    friday = results[4][1]
    assert (friday.state.qty.tolist(), friday.state.cash_minor) == ([33], 101)
    assert friday.mark.tolist() == [303.0]  # Thursday's 101 in the new shares' terms


def test_the_reference_falls_back_to_the_last_valid_close() -> None:
    """5.6.5 with no `reference_price` (#1086 Decisions): X closes at 10,000 on Monday, is
    halted Tuesday and Wednesday, and opens on Thursday at 13,000. Thursday's reference is
    Monday's close across the halt, so U = 13,000 and the open buy due then is
    `blocked(limit_up)`; the pack's ratio is 0.30."""
    nan = np.nan
    feed = _one_name([10_000.0, nan, nan, 13_000.0, 13_000.0], [0, 2, 2, 0, 0], [])
    one = np.full((5, 1), nan)
    flags = np.full((5, 1), -1, np.int8)
    given = PriceLimits(one, one, one, one, one, np.full((5, 1), 0.30), flags, flags,
                        np.zeros((5, 1), np.bool_))  # fmt: skip
    feed = Feed(dataclasses.replace(feed.view, price_limits=given))
    state = o.add(AccountState.start(1, 10_000_000), instrument_idx=0, side=o.Side.BUY,
                  requested_qty=100, decision_price=10_000.0, eligible_from_session=3)  # fmt: skip
    for t in range(4):
        inputs = feed.inputs(t, state)
        result = step_session(state, inputs, SimConfig())
        feed.seen(result)
        state = result.state
    assert inputs.limits is not None
    assert inputs.limits.previous_close.tolist() == [10_000.0]
    assert [(e.kind, e.reason) for _, e in result.events if e.kind == "blocked"] == [
        ("blocked", "limit_up")]  # fmt: skip


def _from_tuesday(closes: list[float], status: list[int], rows: list[dict[str, object]],
                  held: int) -> list[StepResult]:  # fmt: skip
    """A run from Tuesday to Friday of X, `held` shares at its start, the view's closes before
    it Monday's 100 (`close_before`), the bars from Tuesday on as given."""
    whole = _one_name([100.0, *closes], [0, *status], rows).view
    view = dataclasses.replace(whole, first=1, open_price=whole.open_price[1:],
                               close_price=whole.close_price[1:], obs_status=whole.obs_status[1:],
                               close_before=np.array([100.0]),
                               close_before_session=np.array([0]))  # fmt: skip
    feed = Feed(view)
    state = dataclasses.replace(AccountState.start(1, 0), qty=np.array([held]),
                                sellable_qty=np.array([held]))  # fmt: skip
    results = []
    for t in range(1, 5):
        result = step_session(state, feed.inputs(t, state), SimConfig())
        feed.seen(result)
        results.append(result)
        state = result.state
    return results


def test_a_late_event_in_a_run_that_starts_later() -> None:
    # #984's notes, a run that starts on Tuesday, the calendar's second session.
    # (1) X halted Tuesday to Friday, its last valid close Monday's 100, before the run; the
    # 1-for-3 consolidation effective Thursday, applied late at Friday's start: its fraction
    # (1 old share of 100) is paid at Monday's 100, as the stale price is, not stopped.
    nan = np.nan
    halted = _from_tuesday([nan] * 4, [2] * 4, [LATE], 100)
    assert [r.mark.tolist() for r in halted[:3]] == [[100.0]] * 3
    assert (halted[3].state.qty.tolist(), halted[3].state.cash_minor) == ([33], 100)
    # (3) A 2-for-1 split effective Tuesday, the run's first session, first known Tuesday
    # afternoon, applied late at Wednesday's start: it reads the holding at the start of the
    # session before the run, Monday's, and the resolver at Tuesday's start, before it.
    split = LATE | {"kind": "split", "ex_date": DAYS[1], "ts_effective": OPENS[1],
                    "ts_announced": OPENS[1] + dt.timedelta(hours=7), "ratio_num": 2,
                    "ratio_den": 1, "ratio_new_per_old": 2.0, "price_factor": 0.5,
                    "share_factor": 2.0}  # fmt: skip
    traded = _from_tuesday([100.0, 50.0, 50.0, 50.0], [0] * 4, [split], 100)
    assert [r.state.qty.tolist() for r in traded] == [[100], [200], [200], [200]]
    assert traded[0].value_minor == traded[1].value_minor == 10_000
    # (2) A view with the closes before the run but not their sessions, or the other way.
    view = _one_name([100.0] * 5, [0] * 5, []).view
    for one in (dataclasses.replace(view, close_before=np.array([100.0])),
                dataclasses.replace(view, close_before_session=np.array([0]))):  # fmt: skip
        with pytest.raises(AssertionError, match="closes before the run"):
            Feed(one)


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


TRADED, NO_TRADE, HALTED, NO_BAR = 0, 1, 2, -1  # the block's state codes
SPLIT = {"event_id": "S", "instrument_id": "X", "kind": "split", "ratio_num": 2, "ratio_den": 1,
         "ratio_new_per_old": 2.0, "price_factor": 0.5, "share_factor": 2.0,
         "affects": "split_and_total", "factor_method": "ratio",
         "pay_date_status": "not_applicable", "status": "effective"}  # fmt: skip


def _adv_of(volume: list[float], status: list[int], t: int,
            rows: tuple[dict[str, object], ...] = ()) -> tuple[float, int]:  # fmt: skip
    """X's `adv` and `adv_sessions` in session `t` (a calendar position) of a view that starts
    there, the sessions before it held as the view's rows before its first (5.6.6), two more
    than the window reaches, so a window read one session too far shows."""
    days = tuple(dt.date(2020, 1, 1) + dt.timedelta(days=k) for k in range(len(volume)))
    opens = tuple(dt.datetime(d.year, d.month, d.day, tzinfo=dt.UTC) for d in days)
    table = pa.Table.from_pylist(list(rows)) if rows else None
    low, cell = max(0, t - 22), [[v] for v in volume]
    view = MarketView(
        market="KR", snapshot_id="s", producer="p", currency="KRW", minor_unit=0,
        calendar=days, ts_open=opens, first=t, instruments=("X",), lot=np.ones(1, np.int64),
        open_price=np.full((len(days) - t, 1), 10_000.0),
        close_price=np.full((len(days) - t, 1), 10_000.0),
        obs_status=np.array([[s] for s in status[t:]], np.int8), halted_full_day=None,
        actions=lambda ts: ResolvedActions({} if table is None else resolve(table, ts).chains),
        volume=np.array(cell[t:]), volume_before=np.array(cell[low:t]),
        status_before=np.array([[s] for s in status[low:t]], np.int8),
    )  # fmt: skip
    got = Feed(view).inputs(t, AccountState.start(1, 0))
    assert got.adv is not None
    assert got.adv_sessions is not None
    return float(got.adv[0]), int(got.adv_sessions[0])


def test_adv_counts_traded_and_no_trade_sessions() -> None:
    """G-11 (5.6.6): listed at position 1, halted at 4, held with no trades at 6, 10,000 shares
    on every other bar to session 11. Session 11's window, 1..10, holds 9 sessions that count,
    the halted one out and the no-trade one in at 0 (80,000 / 9); session 12's holds 10, ADV
    (9 x 10,000 + 0) / 10 = 9,000. The session itself is never in it (INV-01): session 12's
    own volume of 1 changes nothing."""
    volume = [math.nan, 10_000, 10_000, 10_000, 0, 10_000, 0, *[10_000] * 5, 1]
    status = [NO_BAR, *[TRADED] * 3, HALTED, TRADED, NO_TRADE, *[TRADED] * 6]
    adv, counted = _adv_of(volume, status, 11)
    assert (adv, counted) == (pytest.approx(80_000 / 9), 9)  # type: ignore[comparison-overlap]
    assert _adv_of(volume, status, 12) == (9_000.0, 10)


def test_adv_reads_twenty_sessions_before_the_run() -> None:
    """G-10's session 3 (5.6.6): 20 sessions of 10,000 shares, then session 2's 3,000; the window
    of session 3 is the 20 before it, -17..2, so ADV = (19 x 10,000 + 3,000) / 20 = 9,650. The
    rows before the run's first session hold the window. Sessions -19 and -18 (positions 0 and
    1, outside the window) and session 3 itself trade 1 share: a window read one too far, or
    moved one later, gives another ADV."""
    volume = [1.0, 1.0, *[10_000.0] * 19, 3_000.0, 1.0]  # positions 0..22
    assert _adv_of(volume, [TRADED] * 23, 22) == (9_650.0, 20)


def test_adv_brings_a_split_to_the_sessions_units() -> None:
    """5.6.6's t-based volume (5.3.3, 5.3.4): a 2-for-1 split effective at position 15 doubles the
    volumes before it, 1,000 shares then 2,000, so ADV is 2,000 over the 20 sessions, not 1,250.
    A null `volume` on a traded bar is no observation (#1087 Decisions, 1); nor is a cell an
    event without a quantity factor leaves unadjustable (4.6)."""
    volume = [1_000.0] * 15 + [2_000.0] * 6
    day = dt.datetime(2020, 1, 16, tzinfo=dt.UTC)
    split = {**SPLIT, "ex_date": day.date(), "ts_effective": day,
             "ts_announced": day - dt.timedelta(days=30)}  # fmt: skip
    assert _adv_of(volume, [TRADED] * 21, 20, (split,)) == (2_000.0, 20)
    assert _adv_of(volume, [TRADED] * 21, 20) == (1_250.0, 20)  # without the event
    holed = [*volume[:3], math.nan, *volume[4:]]
    assert _adv_of(holed, [TRADED] * 21, 20, (split,)) == (2_000.0, 19)
    unknown = {**split, "share_factor": None, "ratio_new_per_old": None, "ratio_num": None,
               "ratio_den": None}  # fmt: skip
    assert _adv_of(volume, [TRADED] * 21, 20, (unknown,)) == (2_000.0, 5)
    # A cash dividend in the window changes no share count (5.3.4: volume takes the
    # `split_and_total` events only): the volumes stay as they were.
    dividend = {"event_id": "D", "instrument_id": "X", "kind": "cash_dividend",
                "ts_effective": day, "ts_announced": day - dt.timedelta(days=30),
                "ts_terms_available": day - dt.timedelta(days=30), "status": "effective",
                "revision_of": None, "cash_per_share": 10.0, "ratio_num": None,
                "ratio_den": None, "pay_date": day.date(), "pay_date_status": None,
                "currency": None, "gross_or_net": None}  # fmt: skip
    assert _adv_of(volume, [TRADED] * 21, 20, (dividend,)) == (1_250.0, 20)


def test_market_view_holds_the_adv_window_before_the_run(tmp_path: Path) -> None:
    """With the volume read, the view holds the raw volume and states of the sessions before its
    first that the ADV window reaches (5.6.6): a run from 2020-01-06, calendar position 2, holds
    positions 0 and 1, the bars' own cells."""
    root = make_snapshot(tmp_path, preset="small", markets=("KR",), n_kr=3,
                         start=dt.date(2020, 1, 1), end=dt.date(2020, 2, 28))  # fmt: skip
    snapshot = open_snapshot(DataConfig(path=root),
                             required=CapabilityRequest(frozenset({"backtest"})))  # fmt: skip
    view = market_view(snapshot, "KR", dt.date(2020, 1, 6), dt.date(2020, 1, 10), volume=True)
    days = np.array(view.calendar[:2], dtype="datetime64[D]")
    block = snapshot.market_block("KR", ("volume",), days)
    assert block.instrument_ids == view.instruments
    assert view.volume_before is not None
    assert view.status_before is not None
    assert np.array_equal(view.volume_before, block.values["volume"], equal_nan=True)
    assert np.array_equal(view.status_before, block.obs_status)
    inputs = Feed(view).inputs(2, AccountState.start(3, 0))
    assert inputs.adv_sessions is not None
    assert inputs.adv_sessions.tolist() == ((block.obs_status == 0) | (block.obs_status == 1)
                                            ).sum(axis=0).tolist()  # fmt: skip
    plain = market_view(snapshot, "KR", dt.date(2020, 1, 6), dt.date(2020, 1, 10))
    assert (plain.volume_before, Feed(plain).inputs(2, AccountState.start(3, 0)).adv) == (
        None, None)  # fmt: skip
