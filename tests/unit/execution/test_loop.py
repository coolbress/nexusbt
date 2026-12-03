"""Spec 5.6.3: the session loop's skeleton, the seven phases in order (T3.4, #911). Two
instruments X and Y in won; every expected number is written by hand."""

from __future__ import annotations

import dataclasses
import datetime as dt
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pyarrow as pa
import pytest

import nexusbt as nx
import nexusbt.accounting as accounting
import nexusbt.contracts as c
import nexusbt.execution._loop as loop
import nexusbt.execution._simulate as sim
from nexusbt.accounting import AccountState
from nexusbt.accounting._journal import KINDS
from nexusbt.contracts import ExecutionAtPolicy, OrderTypePolicy, Phase, SessionInputs
from nexusbt.data import CapabilityRequest, DataConfig, market_view, open_snapshot
from nexusbt.execution import SimConfig, StepResult, step_session
from nexusbt.execution import _orders as o
from nexusbt.execution._feed import Feed
from nexusbt.execution._loop import PHASES, one_reason
from nexusbt.execution._orders import At, Side, Status, Tif
from nexusbt.execution._resume import cut, restore
from nexusbt.execution._simulate import simulate, weights
from nexusbt.portfolio import build_targets
from nexusbt.testing.synth import make_snapshot
from nexusbt_tds.actions import resolve

pytestmark = pytest.mark.unit
NAN = float("nan")


def session(n: int, opens: list[float], closes: list[float], marks: list[float] | None = None,
            weight: list[float] | None = None) -> SessionInputs:  # fmt: skip
    """Session `n`: the opens and closes of X and Y, and the valuation prices where a close is
    missing."""
    target = None if weight is None else np.array(weight)
    return SessionInputs(n, np.array(opens), np.array(closes), np.array(marks or closes),
                         np.ones(2, np.int64), 0, target)  # fmt: skip


def run(state: AccountState, config: SimConfig, *sessions: SessionInputs) -> StepResult:
    for inputs in sessions:
        result = step_session(state, inputs, config)
        state = result.state
    return result


def told(result: StepResult) -> list[tuple[str, int, str, str | None, int]]:
    return [(p.name, e.order_seq, e.kind, e.reason, e.qty) for p, e in result.events]


def quantities(state: AccountState, row: int) -> tuple[int, ...]:
    return tuple(int(getattr(state, f"order_{k}_qty")[row])
                 for k in ("requested", "filled", "cancelled", "remaining"))  # fmt: skip


def test_phase_order_skeleton() -> None:
    assert [p.name for p in PHASES] == ["SESSION_START", "OPEN", "INTRADAY", "CLOSE_FILL",
                                        "CLOSE_MARK", "DECISION", "SESSION_END"]  # fmt: skip
    assert list(PHASES) == sorted(Phase)
    config, start = SimConfig(), AccountState.start(2, 1_000_000)
    # Session 1: 1,000,000 won, half into X at 100. The order is made at the decision, last.
    decided = session(1, [100, 50], [100, 50], weight=[0.5, 0])
    one = step_session(start, decided, config)
    assert [len(s.order_seq) for s in one.after] == [0, 0, 0, 0, 0, 1, 1]
    assert (one.events, one.value_minor, quantities(one.state, 0)) == (
        (), 1_000_000, (5_000, 0, 0, 5_000))  # fmt: skip
    made = one.state
    assert (made.order_status[0], made.order_at[0], made.order_tif[0]) == (
        Status.NEW, At.OPEN, Tif.GTC)  # fmt: skip
    assert (made.order_eligible_from_session[0], made.order_max_age_sessions[0]) == (2, 20)
    # Session 2: accepted at the start, filled at the open of 102, valued at the close of 110;
    # then the decision moves the half to Y at 50: V = 490,000 + 5,000 x 110 = 1,040,000.
    two = step_session(made, session(2, [102, 50], [110, 50], weight=[0, 0.5]), config)
    assert told(two) == [("SESSION_START", 0, "ACCEPTED", None, 0),
                         ("OPEN", 0, "fill", None, 5_000)]  # fmt: skip
    assert [s.cash_minor for s in two.after] == [1_000_000, *[490_000] * 6]
    assert [int(s.qty[0]) for s in two.after] == [0, *[5_000] * 6]
    assert two.value_minor == 1_040_000
    assert two.state.order_side.tolist() == [Side.BUY, Side.SELL, Side.BUY]
    assert two.state.order_requested_qty.tolist() == [5_000, 5_000, 10_400]
    # Session 3: X's bar has no open, so its sell waits and is one session older; the buy of Y fills
    # at 40 from the cash there is: 490,000 - 416,000.
    halted = session(3, [NAN, 40], [NAN, 40], [110, 40])
    three = step_session(two.state, halted, config)
    assert told(three) == [("SESSION_START", 1, "ACCEPTED", None, 0),
                           ("SESSION_START", 2, "ACCEPTED", None, 0),
                           ("OPEN", 1, "blocked", "no_open", 5_000),  # #912; #914, 21
                           ("OPEN", 2, "fill", None, 10_400)]  # fmt: skip
    assert (three.state.cash_minor, three.value_minor) == (74_000, 1_040_000)
    assert three.state.order_age_sessions.tolist() == [0, 1, 0]
    # At 50 the buy would take 520,000 from 490,000: it is scaled to the cash (#913), 9,800
    # bought for 490,000 and 600 cancelled, not a debt.
    tight = step_session(two.state, session(3, [NAN, 50], [NAN, 50], [110, 50]), config)
    assert told(tight)[-2:] == [("OPEN", 2, "fill", None, 9_800),
                                ("OPEN", 2, "qty_cancelled", "insufficient_cash", 600)]  # fmt: skip
    assert (tight.state.cash_minor, quantities(tight.state, 2)) == (0, (10_400, 9_800, 600, 0))
    # An order at the close fills in `close_fill`, at the close.
    at_close = SimConfig(at=ExecutionAtPolicy.CLOSE)
    late = run(start, at_close, decided, session(2, [90, 50], [80, 50]))
    assert told(late)[1] == ("CLOSE_FILL", 0, "fill", None, 5_000)
    assert late.state.cash_minor == 600_000
    # A new decision replaces what waits (5.6.3 (7)): 0.3 of 1,000,000 at the stale 100.
    off = [NAN, 50]
    again = run(start, config, decided, session(2, off, off, [100, 50], weight=[0.3, 0]))
    assert told(again) == [("SESSION_START", 0, "ACCEPTED", None, 0),
                           ("DECISION", 0, "CANCELLED", "replaced", 5_000)]  # fmt: skip
    assert (quantities(again.state, 0), quantities(again.state, 1)) == (
        (5_000, 0, 5_000, 0), (3_000, 0, 0, 3_000))  # fmt: skip
    # Expiry at `close_mark`: a day order at the end of its session, a GTC order at its age.
    day = run(start, replace(config, tif="day"), decided, session(2, off, off, [100, 50]))
    assert told(day)[1:] == [("OPEN", 0, "blocked", "no_open", 5_000),  # before `EXPIRED`
                             ("CLOSE_MARK", 0, "EXPIRED", "day_end", 5_000)]  # fmt: skip
    wait = session(2, off, off, [100, 50]), session(3, off, off, [100, 50])
    old = run(start, replace(config, max_age_sessions=2), decided, *wait)
    assert told(old) == [("OPEN", 0, "blocked", "no_open", 5_000),
                         ("CLOSE_MARK", 0, "EXPIRED", "max_age", 5_000)]  # fmt: skip
    assert (quantities(old.state, 0), int(old.state.order_age_sessions[0])) == (
        (5_000, 0, 5_000, 0), 2)  # fmt: skip
    ageless = run(start, replace(config, max_age_sessions=None), decided, *wait)
    assert told(ageless) == [("OPEN", 0, "blocked", "no_open", 5_000)]  # it waits, not ends
    # `decision_price` is the price the quantity was sized with (#911 Decisions): 10 X held,
    # no bar on the day of the decision, the last close 12,000, X out of the target.
    held = replace(AccountState.start(2, 0), qty=np.array([10, 0]), sellable_qty=np.array([10, 0]))
    sold = step_session(held, session(1, off, off, [12_000, 50], weight=[0, 0]), config)
    assert (sold.state.order_side.tolist(), quantities(sold.state, 0)) == (
        [Side.SELL], (10, 0, 0, 10))  # fmt: skip
    assert sold.state.order_decision_price.tolist() == [12_000.0]
    # What the skeleton does not do yet stops the run.
    code = np.array([1], np.int8)  # a limit order, an exit order
    for other in (replace(made, order_type=code), replace(made, order_purpose=code)):
        with pytest.raises(NotImplementedError, match="limit, stop and exit orders"):
            step_session(other, decided, config)
    short = session(1, [100, 50], [100, 50], weight=[-0.5, 0])
    asked = (decided, replace(config, order_type=OrderTypePolicy.LIMIT)), (short, config), (
        decided, replace(config, information_lag_sessions=1))  # fmt: skip
    for inputs, knobs in asked:
        with pytest.raises(NotImplementedError, match="limit orders, an information lag and short"):
            step_session(start, inputs, knobs)
    with pytest.raises(AssertionError, match="session 1: a holding has no valuation price"):
        step_session(held, session(1, off, off), config)  # 10 X held, no price for X
    owed = replace(start, entitlement_qty=np.array([10]))  # of unknown amount: left out of V
    assert step_session(owed, decided, config).value_minor == 1_000_000
    # `import nexusbt` binds the name (#911 Decisions).
    assert str(nx.describe(nx.execution)).startswith("Status           | Allowed transitions")


def test_one_reason_reads_a_rebase_that_cancelled() -> None:
    # 5.6.2: a session's `blocked` is not recorded where quantity left the order; a rebase is
    # such an event only with `split_fraction` (#914 Decisions, 6).
    waits = o.OrderEvent(0, "blocked", "halted", 0, Status.ACCEPTED)
    for reason, kept in ((None, 2), ("split_fraction", 1)):
        rebased = o.OrderEvent(0, "order_rebased", reason, int(reason is not None), Status.ACCEPTED)
        events = [(Phase.SESSION_START, rebased), (Phase.OPEN, waits)]
        assert len(one_reason(events)) == kept
        assert one_reason(events)[0] == (Phase.SESSION_START, rebased)


def test_one_reason_keeps_every_quantity_event() -> None:
    # #918 Decisions, 5: a buy of 105 rebased by a 1-for-10 consolidation to 10, 5 to
    # `split_fraction`; the cash buys 8 at the open and 2 go to `insufficient_cash`. Both
    # rows stay, adding to the 7 cancelled; the last is the session's reason, the reports'.
    e = o.OrderEvent
    rebased = (Phase.SESSION_START, e(0, "order_rebased", "split_fraction", 5, Status.ACCEPTED))
    bought = (Phase.OPEN, e(0, "fill", None, 8, Status.PARTIALLY_FILLED))
    short = (Phase.OPEN, e(0, "qty_cancelled", "insufficient_cash", 2, Status.FILLED))
    kept = one_reason([rebased, bought, short])
    assert kept == (rebased, bought, short)
    assert sum(ev.qty for _, ev in kept if ev.reason) == 7
    # A consolidation that takes an order of 5 to 0: its rebase (5) and its end (0) both stay.
    to_zero = [
        (Phase.SESSION_START, e(3, "order_rebased", "split_fraction", 5, Status.ACCEPTED)),
        (Phase.SESSION_START, e(3, "CANCELLED", "split_fraction", 0, Status.CANCELLED)),
    ]
    assert one_reason(to_zero) == tuple(to_zero)
    # An exit order resized smaller is such an event too (5.6.2): a `blocked` one is dropped.
    resized = (Phase.SESSION_START, e(4, "exit_resized", "exit_resized", 30, Status.ACCEPTED))
    blocked = (Phase.OPEN, e(4, "blocked", "halted", 70, Status.ACCEPTED))
    assert one_reason([resized, blocked]) == (resized,)
    # #914's note: a rebase with no reason, then 50 of a sell blocked as `not_sellable`: the
    # rebase moved no quantity out, so the `blocked` event is the reason, and both are kept.
    plain = (Phase.SESSION_START, e(1, "order_rebased", None, 0, Status.ACCEPTED))
    sellable = (Phase.OPEN, e(1, "fill", None, 100, Status.PARTIALLY_FILLED))
    over = (Phase.OPEN, e(1, "blocked", "not_sellable", 50, Status.PARTIALLY_FILLED))
    assert one_reason([plain, sellable, over]) == (plain, sellable, over)
    # A halted order of 100 that a new decision replaces: its `CANCELLED` event, no `blocked`.
    halted = (Phase.OPEN, e(2, "blocked", "halted", 100, Status.ACCEPTED))
    replaced = (Phase.DECISION, e(2, "CANCELLED", "replaced", 100, Status.CANCELLED))
    assert one_reason([halted, rebased, replaced]) == (rebased, replaced)


def test_new_stock_dividend_shares_sell_at_the_pay_dates_open() -> None:
    # #914 Decisions, 1: 100 shares of X and 10 new ones by a stock dividend, locked until
    # session 4, the pay date's; a sell of 110 decided the evening before fills 110 at that
    # open, at 10,000 won.
    held = replace(AccountState.start(2, 0), qty=np.array([110, 0]),
                   sellable_qty=np.array([100, 0]),
                   locked_until_session=np.array([4, -1], np.int32))  # fmt: skip
    held = o.add(held, instrument_idx=0, side=Side.SELL, requested_qty=110,
                 decision_price=1e4, eligible_from_session=4)  # fmt: skip
    paid = step_session(held, session(4, [10_000, 50], [10_000, 50]), SimConfig())
    assert told(paid) == [("SESSION_START", 0, "ACCEPTED", None, 0), ("OPEN", 0, "fill", None, 110)]
    assert [int(s.sellable_qty[0]) for s in paid.after[:2]] == [110, 0]
    assert (paid.state.cash_minor, int(paid.state.qty[0])) == (1_100_000, 0)
    assert paid.state.locked_until_session.tolist() == [-1, -1]
    # A session earlier the 10 are still locked: `session_start` leaves 100 sellable.
    early = replace(held, order_eligible_from_session=np.array([5], np.int32))
    kept = step_session(early, session(3, [10_000, 50], [10_000, 50]), SimConfig()).state
    assert (int(kept.sellable_qty[0]), int(kept.locked_until_session[0])) == (100, 4)


DAYS = tuple(dt.date(2020, 1, d) for d in (6, 7, 8, 9, 10))  # Monday to Friday
OPENS = tuple(dt.datetime(d.year, d.month, d.day, tzinfo=dt.UTC) for d in DAYS)
TOP2 = nx.top(2)


def scores(cells: dict[dt.date, dict[str, float]]) -> c.FactorFrame:
    """KR scores at each decision, made at the session's close."""
    rows = [{"market": "KR", "session_date": day, "decision_ts": OPENS[DAYS.index(day)]
             + dt.timedelta(hours=7), "instrument_id": name, "score": score}
            for day, named in cells.items() for name, score in named.items()]  # fmt: skip
    return c.FactorFrame(pa.Table.from_pylist(rows))


def decide(found: c.FactorFrame, days: tuple[dt.date, ...] = DAYS) -> c.TargetFrame:
    made = tuple(OPENS[DAYS.index(d)] + dt.timedelta(hours=7) for d in days)
    grid = c.DecisionGrid("KR", "XKRX", "KR_close", days[0], days[-1], days, made)
    return build_targets(found, TOP2, grid)[0]


def flat(names: tuple[str, ...], rows: list[dict[str, object]]) -> c.MarketView:
    """`names` in won at 100 every day of `DAYS`, `rows` their corporate actions."""
    n, table = len(names), pa.Table.from_pylist(rows) if rows else None
    prices = np.full((len(DAYS), n), 100.0)
    return c.MarketView(
        market="KR", snapshot_id="s", producer="p", currency="KRW", minor_unit=0,
        calendar=DAYS, ts_open=OPENS, first=0, instruments=names, lot=np.ones(n, np.int64),
        open_price=prices, close_price=prices, obs_status=np.zeros((len(DAYS), n), np.int8),
        halted_full_day=None,
        actions=lambda ts: c.ResolvedActions({} if table is None else resolve(table, ts).chains),
    )  # fmt: skip


def test_simulate_equals_stepwise(tmp_path: Path) -> None:
    # A synthetic package (KR, 3 names, a full-day halt of KR:T00002) through `simulate`, and
    # the same targets through `Feed` and `step_session` one session at a time: the same
    # state, events and value after every session.
    halt = {"dataset": "tradability_daily", "instrument_id": "KR:T00002",
            "session_date": dt.date(2020, 1, 8), "halted_full_day": True}  # fmt: skip
    root = make_snapshot(tmp_path, preset="small", markets=("KR",), n_kr=3,
                         start=dt.date(2020, 1, 1), end=dt.date(2020, 1, 31),
                         events=[halt])  # fmt: skip
    snapshot = open_snapshot(DataConfig(path=root),
                             required=CapabilityRequest(frozenset({"backtest"})))  # fmt: skip
    view = market_view(snapshot, "KR", DAYS[0], DAYS[-1])
    turns = {d: {"KR:T00001": 3.0 - k % 3, "KR:T00002": 2.0, "KR:T00003": 1.0 + k % 2}
             for k, d in enumerate(DAYS)}  # fmt: skip
    targets, start = decide(scores(turns)), AccountState.start(3, 30_000_000)
    run = simulate(targets, view, SimConfig(), start, None)
    feed, state, decided = Feed(view), start, weights(targets, view)
    assert run.sessions == tuple(range(view.first, view.first + 5))
    for t, done in zip(run.sessions, run.steps, strict=True):
        if t < run.sessions[-1]:
            step = step_session(state, feed.inputs(t, state, decided.get(t)), SimConfig())
        else:  # the run's last session, up to its valuation (#918 Decisions, 9)
            inputs = feed.inputs(t, state)
            valued = loop.run_phases(loop.Partial(state), inputs, SimConfig(), Phase.CLOSE_MARK)
            step = loop.finish(valued, inputs, Phase.CLOSE_MARK)
        feed.seen(step)
        state = step.state
        # `repr` and bytes, so that a NaN price equals a NaN price
        assert (repr(step.events), step.value_minor, step.mark.tobytes()) == (
            repr(done.events), done.value_minor, done.mark.tobytes())  # fmt: skip
        assert same(step.state, done.state)
        assert all(same(x, y) for x, y in zip(step.after, done.after, strict=True))
        assert (repr(step.mark_status), step.entries) == (repr(done.mark_status), done.entries)
    assert same(run.state, state)
    assert any(e.kind == "fill" for s in run.steps for _, e in s.events)


def same(a: AccountState, b: AccountState) -> bool:
    """Two states cell for cell, a NaN equal to a NaN."""

    def cell(v: object) -> object:
        if isinstance(v, np.ndarray):
            return (v.dtype.str, v.tobytes())
        return v.to_pylist() if isinstance(v, pa.Array) else v

    return all(cell(getattr(a, f.name)) == cell(getattr(b, f.name))
               for f in dataclasses.fields(a))  # fmt: skip


#: Case 6, run in a fresh process: three names tied on score, two taken by the hash key
#: (3.7), and the run's every state and event hashed.
DETERMINISM = """
import dataclasses, datetime as dt, hashlib, sys
from pathlib import Path
import numpy as np, pyarrow as pa
import nexusbt as nx
from nexusbt.accounting import AccountState
from nexusbt.contracts import DecisionGrid, FactorFrame
from nexusbt.data import CapabilityRequest, DataConfig, market_view, open_snapshot
from nexusbt.execution import SimConfig, simulate
from nexusbt.portfolio import build_targets
snapshot = open_snapshot(DataConfig(path=Path(sys.argv[1])),
                         required=CapabilityRequest(frozenset({"backtest"})))
days = tuple(dt.date(2020, 1, d) for d in (6, 7, 8, 9, 10))
at = tuple(dt.datetime(d.year, d.month, d.day, 7, tzinfo=dt.UTC) for d in days)
rows = [{"market": "KR", "session_date": d, "decision_ts": a, "instrument_id": f"KR:T0000{k}",
         "score": 1.0} for d, a in zip(days, at) for k in (3, 1, 2)]
grid = DecisionGrid("KR", "XKRX", "KR_close", days[0], days[-1], days, at)
targets = build_targets(FactorFrame(pa.Table.from_pylist(rows)), nx.top(2), grid)[0]
run = simulate(targets, market_view(snapshot, "KR", days[0], days[-1]), SimConfig(),
               AccountState.start(3, 30_000_000), None)
digest = hashlib.sha256()
for step in run.steps:
    for f in dataclasses.fields(step.state):
        v = getattr(step.state, f.name)
        digest.update(repr(v.tolist() if hasattr(v, "tolist") else v).encode())
    digest.update(repr(step.events).encode())
fills = sum(e.kind == "fill" for step in run.steps for _, e in step.events)
print(digest.hexdigest(), fills, sorted(set(targets.table["instrument_id"].to_pylist())))
"""


def test_simulate_is_the_same_in_two_fresh_processes(tmp_path: Path) -> None:
    # Case 6, INV-09: two runs in new processes with different PYTHONHASHSEED give the same
    # bytes; the tie breaks by 3.7's hash key, not by a set's or a dict's order.
    root = make_snapshot(tmp_path, preset="small", markets=("KR",), n_kr=3,
                         start=dt.date(2020, 1, 1), end=dt.date(2020, 1, 31))  # fmt: skip
    out = []
    for seed in ("0", "1"):
        script = [sys.executable, "-c", DETERMINISM, str(root)]
        done = subprocess.run(script, check=True, env=os.environ | {"PYTHONHASHSEED": seed},  # noqa: S603 - this interpreter, a script of this module
                              capture_output=True, text=True)  # fmt: skip
        out.append(done.stdout)
    assert out[0] == out[1]
    _, fills, names = out[0].split(" ", 2)
    assert int(fills) > 0  # the hashes cover trades, not an empty run
    assert names.strip() == "['KR:T00001', 'KR:T00002']"  # hash order 2, 1, 3


def test_simulate_rejects_a_gone_name_and_keeps_its_weight_in_cash() -> None:
    # Case 7 and #918 Decisions, 7: X cash-merged on Monday, its bars still in the data;
    # Tuesday's decision picks X and Y at 50% each. Wednesday X's order is
    # `REJECTED(no_instrument)` and its 50% stays cash; Y is bought at 100. (The universe that
    # does not offer a name after its `last_session` is `tests/unit/pipeline/test_universe.py
    # ::test_listed_until_the_last_session`.)
    merger = {"event_id": "M", "instrument_id": "X", "kind": "cash_merger",
              "ts_effective": OPENS[0], "ts_announced": OPENS[0] - dt.timedelta(days=30),
              "ts_terms_available": OPENS[0] - dt.timedelta(days=30), "status": "effective",
              "revision_of": None, "cash_per_share": 110.0}  # fmt: skip
    view = flat(("X", "Y", "Z"), [merger])
    targets = decide(scores({DAYS[1]: {"X": 3.0, "Y": 2.0, "Z": 1.0}}), DAYS[1:2])
    run = simulate(targets, view, SimConfig(), AccountState.start(3, 1_000_000), None)
    wednesday = [(p.name, e.order_seq, e.kind, e.reason) for p, e in run.steps[2].events]
    assert ("SESSION_START", 0, "REJECTED", "no_instrument") in wednesday
    # Z, third, is not picked in X's place: no order of Z, and nothing held.
    assert (run.state.qty.tolist(), run.state.cash_minor) == ([0, 5_000, 0], 500_000)
    assert 2 not in run.state.order_instrument_idx.tolist()


def test_held_name_turning_nan_is_sold() -> None:
    # Case 3: A, B and C at 100; Monday picks A and B. From Tuesday A's score is NaN: only
    # finite scores are selected (3.7), so A's `T_i = 0` (5.6.7) and the whole holding is
    # sold once, at Wednesday's open; it stays NaN, and no second sell follows.
    turns = {d: {"A": NAN if k else 3.0, "B": 2.0, "C": 1.0} for k, d in enumerate(DAYS)}
    names, start = ("A", "B", "C"), AccountState.start(3, 1_000_000)
    run = simulate(decide(scores(turns)), flat(names, []), SimConfig(), start, None)
    state = run.state
    a = state.order_instrument_idx == 0
    sides = list(zip(state.order_side[a].tolist(), state.order_requested_qty[a].tolist(),
                     state.order_status[a].tolist(), strict=True))  # fmt: skip
    assert sides == [(Side.BUY, 5_000, Status.FILLED), (Side.SELL, 5_000, Status.FILLED)]
    assert [int(s.state.qty[0]) for s in run.steps] == [0, 5_000, 0, 0, 0]
    assert state.qty.tolist() == [0, 5_000, 5_000]


def resumed_week() -> tuple[c.TargetFrame, c.MarketView, AccountState]:
    """X and Y at 100, X halted on Wednesday; 100 X held, no cash. Monday's decision takes Y,
    Tuesday's X, Wednesday's Y again. Y pays 10.00 a share, ex Wednesday, paid Thursday."""
    dividend = {"event_id": "D", "instrument_id": "Y", "kind": "cash_dividend",
                "ts_effective": OPENS[2], "ts_announced": OPENS[0] - dt.timedelta(days=30),
                "ts_terms_available": OPENS[0] - dt.timedelta(days=30), "status": "effective",
                "revision_of": None, "cash_per_share": 10.0, "ratio_num": None,
                "ratio_den": None, "pay_date": DAYS[3], "pay_date_status": None,
                "currency": None, "gross_or_net": None}  # fmt: skip
    view = flat(("X", "Y"), [dividend])
    prices = view.open_price.copy()
    prices[2, 0] = NAN
    status = view.obs_status.copy()
    status[2, 0] = 2  # halted
    view = replace(view, open_price=prices, close_price=prices, obs_status=status)
    picks = {DAYS[0]: {"Y": 1.0}, DAYS[1]: {"X": 1.0}, DAYS[2]: {"Y": 1.0}}
    made = tuple(OPENS[DAYS.index(d)] + dt.timedelta(hours=7) for d in picks)
    grid = c.DecisionGrid("KR", "XKRX", "KR_close", DAYS[0], DAYS[2], tuple(picks), made)
    targets = build_targets(scores(picks), nx.top(1), grid)[0]
    held = replace(AccountState.start(2, 0), qty=np.array([100, 0]),
                   sellable_qty=np.array([100, 0]))  # fmt: skip
    return targets, view, held


def resume_at(cut_at: int, phase: Phase) -> list[StepResult]:
    """The week, cut after `phase` of session `cut_at` into 5.6.1's bytes and resumed."""
    targets, view, state = resumed_week()
    feed, decided, results = Feed(view), weights(targets, view), []
    for t in range(5):
        inputs = feed.inputs(t, state, decided.get(t))
        if t != cut_at:
            result = step_session(state, inputs, SimConfig())
        else:
            before = loop.run_phases(loop.Partial(state), inputs, SimConfig(), phase)
            back = restore(*cut(before, DAYS[t], ["s"]))
            assert same(back.state, before.state)
            if phase is Phase.SESSION_END:  # finished before the cut; the next starts anew
                assert (back.done, back.events, back.entries) == (None, (), ())
                result = replace(loop.finish(before, inputs), state=back.state)
            else:
                assert repr((back.events, back.entries)) == repr((before.events, before.entries))
                result = loop.finish(loop.run_phases(back, inputs, SimConfig()), inputs)
        feed.seen(result)
        results.append(result)
        state = result.state
    return results


def test_a_dividend_known_at_its_ex_date_is_three_rows() -> None:
    # The week's dividend of 1,000 on Y: on Wednesday its entitlement and its receivable, of
    # one chain, and Thursday its payment (5.9.1's table; #921)
    targets, view, start = resumed_week()
    end = simulate(targets, view, SimConfig(), start, None).steps[-1].state
    chains = end.journal_event_chain_id.to_pylist()
    told = [
        (KINDS[k], int(end.journal_session[n]), int(end.journal_amount_minor[n]))
        for n, k in enumerate(end.journal_kind.tolist())
    ]
    assert told == [("dividend_entitlement", 2, 1_000), ("receivable_booked", 2, 1_000),
                    ("receivable_paid", 3, 1_000)]  # fmt: skip
    assert len(set(chains)) == 1


def test_resume_at_phase_boundary() -> None:
    # Cases 4 and 5, INV-07, INV-10, #918 Decisions, 8.
    targets, view, start = resumed_week()
    whole = simulate(targets, view, SimConfig(), start, None).steps
    told = [[(p.name, e.order_seq, e.kind, e.reason, e.qty) for p, e in s.events] for s in whole]
    # Case 5: Tuesday's open sells 100 X for 10,000 and buys 100 Y with it.
    assert [e for e in told[1] if e[0] == "OPEN"] == [("OPEN", 0, "fill", None, 100),
                                                      ("OPEN", 1, "fill", None, 100)]  # fmt: skip
    # Wednesday: the buy of 100 X blocked by the halt and replaced by that day's decision
    # records `CANCELLED(replaced)` alone; the dividend of 1,000 is booked at its start and
    # paid Thursday, which buys 110 Y with it.
    assert [e for e in told[2] if e[1] == 3] == [("SESSION_START", 3, "ACCEPTED", None, 0),
                                                 ("DECISION", 3, "CANCELLED", "replaced",
                                                  100)]  # fmt: skip
    assert whole[2].entries[0] == accounting.Event("distributions", 1_000)
    assert (whole[3].state.cash_minor, whole[4].state.qty.tolist()) == (0, [0, 110])
    # Cut after every phase of Wednesday, and after Tuesday's open: each session's events,
    # entries, value and state as in one go; each fill and payment once.
    for at, phase in [(1, Phase.OPEN), *((2, p) for p in Phase)]:
        again = resume_at(at, phase)
        for one, two in zip(whole, again, strict=True):
            assert (repr(one.events), one.entries, one.value_minor) == (
                repr(two.events), two.entries, two.value_minor), (at, phase)  # fmt: skip
            assert same(one.state, two.state)
    # Without the session's table, a resume after Wednesday's open loses that day's entries
    # and its acceptance: the run is not the same (why the checkpoint holds it).
    _, view, state = resumed_week()
    feed, decided = Feed(view), weights(targets, view)
    for t in range(2):
        result = step_session(state, feed.inputs(t, state, decided.get(t)), SimConfig())
        feed.seen(result)
        state = result.state
    inputs = feed.inputs(2, state, decided.get(2))
    opened = loop.run_phases(loop.Partial(state), inputs, SimConfig(), Phase.OPEN)
    cut_events = [(p.name, e.order_seq, e.kind, e.reason, e.qty) for p, e in opened.events]
    assert ("OPEN", 3, "blocked", "halted", 100) in cut_events  # settled away at the end
    bare = replace(opened, events=(), entries=())
    lost = loop.finish(loop.run_phases(bare, inputs, SimConfig()), inputs)
    assert lost.entries == () != whole[2].entries


def test_the_last_session_stops_after_its_valuation() -> None:
    # #918 Decisions, 9, 5.6.14: Friday is the run's last session; 100 X held at 100 and
    # 10,000 in cash. Thursday's decision takes X at 50% (100 shares: no order), Friday's at 0%:
    # run in full it would leave a sell of 100 for an open that does not come. Stopped at the
    # valuation, no order is left, nothing is sold, and Friday has no `decision` event.
    names, ids = ("X",), [f"KR:{d:%Y%m%d}:KR_close" for d in DAYS[3:]]
    targets = c.TargetFrame(
        pa.table({"decision_id": ids[:1], "session_date": [DAYS[3]], "instrument_id": ["X"],
                  "final_weight": [0.5]}),  # Friday's decision has no row: 0%
        pa.table({"decision_id": ids, "n_tied_at_cutoff": pa.array([0, 0], pa.int32())}),
    )  # fmt: skip
    start = replace(AccountState.start(1, 10_000), qty=np.array([100]),
                    sellable_qty=np.array([100]))  # fmt: skip
    run = simulate(targets, flat(names, []), SimConfig(), start, None)
    assert (run.final_open_orders, run.state.qty.tolist(), len(run.steps[-1].after)) == (
        [], [100], 5)  # session_start to close_mark  # fmt: skip
    assert not [e for p, e in run.steps[-1].events if p is Phase.DECISION]
    # Friday run in full instead: its decision leaves a sell of 100 that no open will fill.
    view = flat(names, [])
    feed, state, decided = Feed(view), start, weights(targets, view)
    for t in range(5):
        result = step_session(state, feed.inputs(t, state, decided.get(t)), SimConfig())
        feed.seen(result)
        state = result.state
    waiting = state.order_remaining_qty > 0
    assert (state.order_side[waiting].tolist(), state.order_remaining_qty[waiting].tolist()) == (
        [Side.SELL], [100])  # fmt: skip


@pytest.mark.parametrize(
    ("kind", "affects", "listed"),
    [*((k, "split_and_total", True) for k in
       ("split", "reverse_split", "capital_reduction", "stock_dividend", "bonus_issue",
        "spinoff", "stock_merger", "mixed_merger", "other", "exchange_offer")),
     *((k, "total_only", False) for k in
       ("cash_dividend", "special_dividend", "return_of_capital", "rights_issue",
        "cash_merger", "name_change", "par_change")),
     ("split", "none", False)],
)  # fmt: skip
def test_the_kinds_of_waiting_event_the_end_of_the_run_lists(
    kind: str, affects: str, listed: bool
) -> None:
    """#919 Decisions, 40: an event waiting for its terms on 100 shares of X held through
    its effective session, the second of three; a cash distribution has rows of its own."""
    days = [dt.datetime(2024, 1, d, tzinfo=dt.UTC) for d in (2, 3, 4)]
    chain: Any = SimpleNamespace(effective=True, terms_pending=True, affects=affects,
                                 ts_effective=days[1], kind=kind, instrument_id="X")  # fmt: skip
    market: Any = SimpleNamespace(ts_open=tuple(days), instruments=("X",))
    held = replace(AccountState.start(1, 0), qty=np.array([100]))
    steps: Any = (SimpleNamespace(state=held),) * 3
    got = sim._waiting(market, {"E1": chain}, range(3), held, steps)
    row = {"instrument_id": "X", "kind": kind, "qty": 100, "amount_minor": None}
    assert got == ((row,) if listed else ())


def test_the_end_of_the_run_lists_what_is_still_owed() -> None:
    # 5.6.14 and #919 Decisions, 2: a receivable of 5,000 on X; a payable of 300 on Y, a row
    # of negative amount; a receivable of 0, a row too (Decisions, 39); an entitlement on Y
    # of 100 shares, whose amount found after the fact, 900, is not written; and a share
    # event still waiting, as the run's end found it.
    state = replace(AccountState.start(2, 0), receivable_kind=np.zeros(3, np.int8),
                    receivable_instrument_idx=np.array([0, 1, 0], np.int32),
                    receivable_amount_minor=np.array([5_000, -300, 0]),
                    receivable_pay_session=np.array([7, 8, 8], np.int32),
                    receivable_estimated=np.zeros(3, np.bool_),
                    receivable_ts_known=np.zeros(3, np.int64),
                    entitlement_event_chain_id=pa.array(["E1"]),
                    entitlement_instrument_idx=np.array([1], np.int32),
                    entitlement_qty=np.array([100]),
                    entitlement_ts_terms_expected=np.array([-1]),
                    entitlement_amount_minor=np.array([900]))  # fmt: skip
    split = {"instrument_id": "X", "kind": "split", "qty": 7, "amount_minor": None}
    end = sim.SimResult(state, (), (), ("X", "Y"), {"E1": "cash_dividend"}, (split,))
    assert end.unpaid_receivables == [
        {"instrument_id": "X", "amount_minor": 5_000, "pay_session": 7},
        {"instrument_id": "Y", "amount_minor": -300, "pay_session": 8},
        {"instrument_id": "X", "amount_minor": 0, "pay_session": 8}]  # fmt: skip
    assert end.pending_entitlements == [
        {"instrument_id": "Y", "kind": "cash_dividend", "qty": 100, "amount_minor": None},
        split]  # fmt: skip
