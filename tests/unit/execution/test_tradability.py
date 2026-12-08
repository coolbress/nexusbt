"""Spec 5.6.5 and 5.6.4: a market order does not fill on a bar that is not `traded`, that is
halted all day, or that has no price for its phase (T3.5c, #912). One instrument in cents; a
buy of 100 decided at a close, due the next session. Expected values are written by hand."""

from __future__ import annotations

import datetime as dt
from dataclasses import replace

import numpy as np
import numpy.typing as npt
import pytest

from nexusbt.accounting import AccountState
from nexusbt.config.packs import load_pack
from nexusbt.contracts import ExecutionAtPolicy, PriceLimits, SessionInputs, SnapshotError
from nexusbt.data._block import OBS_STATUS
from nexusbt.execution import SimConfig, StepResult, step_session
from nexusbt.execution import _orders as o
from nexusbt.execution._knobs import refuse_unapplied
from nexusbt.execution._loop import UNSTATED, UNSTATED_FIX
from nexusbt.execution._orders import At, Side
from nexusbt.execution._step import limit_block, limit_prices

pytestmark = pytest.mark.unit
NAN = float("nan")
TRADED, NO_TRADE, HALTED, MISSING, UNSTATED_BAR, NO_BAR = 0, 1, 2, 3, 4, -1
ONE = np.ones(1, np.int64)


def bar(n: int, open_: float, close: float, mark: float, status: int = TRADED,
        halted: bool | None = None, weight: float | None = None) -> SessionInputs:  # fmt: skip
    return SessionInputs(n, np.array([open_]), np.array([close]), np.array([mark]), ONE, 2,
                         None if weight is None else np.array([weight]),
                         np.array([status], np.int8),
                         None if halted is None else np.array([halted]))  # fmt: skip


def due(close: float, config: SimConfig) -> AccountState:
    """10,000.00 in cash and half of it decided at `close`: an order waiting for session 2."""
    start = AccountState.start(1, 1_000_000)
    return step_session(start, bar(1, close, close, close, weight=0.5), config).state


def told(result: StepResult) -> list[tuple[str, str, str | None, int]]:
    return [(p.name, e.kind, e.reason, e.qty) for p, e in result.events]


def test_halted_or_missing_bar_does_not_fill() -> None:
    assert OBS_STATUS.tolist()[:5] == ["traded", "no_trade", "halted", "missing", "unstated"]
    assert OBS_STATUS[NO_BAR] == "absent"
    config = SimConfig()
    accepted = ("SESSION_START", "ACCEPTED", None, 0)
    # The bars of 5.6.5 that block everything, each with its reason of 5.6.2: a halted bar; a
    # traded bar of a day halted in full, open 51.00; a missing bar after a close of 48.00; a
    # `no_trade` bar that has a close of 49.00.
    # The order is for 5,000.00 at the close: 100 at 50.00, 104 at 48.00, 102 at 49.00.
    halted_bar = bar(2, NAN, NAN, 50.0, HALTED)
    quiet_bar = bar(2, NAN, 49.0, 49.0, NO_TRADE)
    bars = [("halted", 50.0, 100, halted_bar),
            ("halted", 50.0, 100, bar(2, 51.0, 51.0, 51.0, TRADED, halted=True)),
            ("missing_bar", 48.0, 104, bar(2, NAN, NAN, 48.0, MISSING)),
            ("no_trade", 49.0, 102, quiet_bar)]  # fmt: skip
    for reason, close, shares, inputs in bars:
        result = step_session(due(close, config), inputs, config)
        assert told(result) == [accepted, ("OPEN", "blocked", reason, shares)]  # #914, 21
        assert (result.state.cash_minor, result.state.qty.tolist()) == (1_000_000, [0])
        assert result.state.order_remaining_qty.tolist() == [shares]
    # Nor at the close, though the `no_trade` bar has a price there: the state comes first.
    at_close = SimConfig(at=ExecutionAtPolicy.CLOSE)
    result = step_session(due(49.0, at_close), quiet_bar, at_close)
    assert told(result) == [accepted, ("CLOSE_FILL", "blocked", "no_trade", 102)]
    assert result.state.cash_minor == 1_000_000
    # An open of -1.00 or 0.00 is no price (4.4): `blocked(no_open)`, not a fill at the close of
    # 50.00, and the run goes on to the next session, whose open of 51.00 is read.
    for open_ in (-1.0, 0.0, NAN):
        result = step_session(due(50.0, config), bar(2, open_, 50.0, 50.0), config)
        assert told(result) == [accepted, ("OPEN", "blocked", "no_open", 100)]
        assert result.state.cash_minor == 1_000_000
        later = step_session(result.state, bar(3, 51.0, 51.0, 51.0), config)
        assert [(e.kind, e.price, e.cash_minor) for _, e in later.events] == [
            ("fill", 51.0, -510_000)]  # fmt: skip
    # A day order that expires in such a session has its `blocked` event before `EXPIRED`.
    day = replace(config, tif="day")
    result = step_session(due(50.0, day), halted_bar, day)
    assert told(result) == [accepted, ("OPEN", "blocked", "halted", 100),
                            ("CLOSE_MARK", "EXPIRED", "day_end", 100)]  # fmt: skip
    # Replaced in that session: the decision's event is the session's one reason (5.6.2).
    again = replace(halted_bar, weight=np.array([0.3]))
    assert told(step_session(due(50.0, config),again, config)) == [
        accepted, ("DECISION", "CANCELLED", "replaced", 100)]  # fmt: skip
    # A bar that states no state stops the run (#912 Decisions): E14, naming where.
    unstated = bar(2, 51.0, 51.0, 51.0, UNSTATED_BAR)
    named = replace(unstated, snapshot_id="s1", producer="synthetic")
    for inputs, package in ((unstated, ("-", "-")), (named, ("s1", "synthetic"))):
        with pytest.raises(SnapshotError) as caught:
            step_session(due(50.0, config), inputs, config)
        error = caught.value
        assert (error.code, error.parts["what"]) == ("E14", UNSTATED.format(i=0, t=2))
        assert error.parts["fix"] == UNSTATED_FIX
        assert error.layer == ("data — snapshot {} / bars / column obs_status / producer {}"
                               .format(*package))  # fmt: skip
    # With the ids and the dates the runner gives, a person reads them (#912's note).
    days = tuple(dt.date(2020, 1, d) for d in (6, 7, 8))
    dated = replace(unstated, instruments=("KR:T00001",), calendar=days)
    with pytest.raises(SnapshotError) as caught:
        step_session(due(50.0, config), dated, config)
    assert caught.value.parts["what"] == (
        "a bar an order is due on has no obs_status: instrument KR:T00001, session 2020-01-08"
    )


def test_no_price_at_the_close_or_no_instrument() -> None:
    """5.6.2 (#1086 Decisions, 1 and 2): a traded bar with no close blocks a close-phase order,
    `blocked(close_not_positive)`, and it carries over; a state's reason comes first. An order
    due in a session where its instrument has no bar, before its listing or after it left, is
    `REJECTED(no_instrument)` at `session_start`, before it is accepted, in either phase."""
    config, at_close = SimConfig(), SimConfig(at=ExecutionAtPolicy.CLOSE)
    accepted = ("SESSION_START", "ACCEPTED", None, 0)
    for close in (NAN, 0.0, -1.0):
        result = step_session(due(50.0, at_close), bar(2, 50.0, close, 50.0), at_close)
        assert told(result) == [accepted, ("CLOSE_FILL", "blocked", "close_not_positive", 100)]
        assert result.state.order_remaining_qty.tolist() == [100]
        assert result.state.cash_minor == 1_000_000
    quiet = bar(2, NAN, 0.0, 50.0, NO_TRADE)  # both: the bar's state is the reason
    assert told(step_session(due(50.0, at_close), quiet, at_close))[-1][2] == "no_trade"
    for config_ in (config, at_close):
        result = step_session(due(50.0, config_), bar(2, NAN, NAN, 50.0, NO_BAR), config_)
        assert told(result) == [("SESSION_START", "REJECTED", "no_instrument", 100)]
        state = result.state
        quantities = [int(getattr(state, f"order_{k}_qty")[0])
                      for k in ("requested", "filled", "cancelled", "remaining")]  # fmt: skip
        assert (quantities, state.cash_minor) == ([100, 0, 100, 0], 1_000_000)
    # Accepted, then no bar and no delisting row that cancels it (5.6.13): not built.
    halted = step_session(due(50.0, config), bar(2, NAN, NAN, 50.0, HALTED), config).state
    with pytest.raises(NotImplementedError, match="an accepted order of a name with no bar"):
        step_session(halted, bar(3, NAN, NAN, 50.0, NO_BAR), config)


def kr(reference: float, previous: float = NAN, up: float = NAN, locked_up: int = -1,
       liquidation: bool = False) -> PriceLimits:  # fmt: skip
    """One name's limit facts at the pack's ratio of 0.30; -1: no lock flag."""

    def one(x: float) -> npt.NDArray[np.float64]:
        return np.array([x])

    return PriceLimits(one(up), one(NAN), one(NAN), one(reference), one(previous), one(0.30),
                       np.array([locked_up], np.int8), np.array([-1], np.int8),
                       np.array([liquidation]))  # fmt: skip


def test_price_limits_only_with_pack() -> None:
    """5.6.5: the limit rule acts only where the session gives the limits, which a market whose
    rules pack has `price_limits` does (KR) and US does not; the `zipline` preset turns it off.
    The buy of 100 decided at 50.00 is due at an open of 65.00, U = 50.00 x 1.3."""
    assert "price_limits" not in load_pack("US")
    assert "price_limits" in load_pack("KR")
    config, at_close = SimConfig(), SimConfig(at=ExecutionAtPolicy.CLOSE)
    at_u = bar(2, 65.0, 65.0, 65.0)
    filled = ("OPEN", "fill", None, 100)
    assert told(step_session(due(50.0, config), at_u, config))[-1] == filled  # US: no rule
    blocked = ("OPEN", "blocked", "limit_up", 100)
    for limits in (kr(50.0), kr(NAN, previous=50.0)):  # the reference, else the previous close
        result = step_session(due(50.0, config), replace(at_u, limits=limits), config)
        assert (told(result)[-1], result.state.cash_minor) == (blocked, 1_000_000)
    zipline = replace(config, tradability_rules="zero_volume_only")
    traded = replace(at_u, limits=kr(50.0), volume=np.array([1_000.0]))
    assert told(step_session(due(50.0, config), traded, zipline))[-1] == filled
    # A given limit price comes first (65.00 < 70.00 x 0.995); liquidation trading has none.
    for limits in (kr(50.0, up=70.0), kr(50.0, liquidation=True)):
        result = step_session(due(50.0, config), replace(at_u, limits=limits), config)
        [fill] = [e for _, e in result.events if e.kind == "fill"]
        assert (fill.qty, fill.counted) == (100, "liquidation_trading_fills"
                                            if limits.liquidation_trading[0] else None)  # fmt: skip
    # At the close: the flag blocks below U and is not counted; a flag of false lets a close at
    # U fill; without a flag the close at U blocks and is counted; a `no_trade` bar's own
    # reason comes first and is not counted.
    cases = [(kr(50.0, locked_up=1), 60.0, TRADED, "limit_up", None),
             (kr(50.0, locked_up=0), 65.0, TRADED, None, None),
             (kr(50.0), 65.0, TRADED, "limit_up", "limit_close_blocks"),
             (kr(50.0), 65.0, NO_TRADE, "no_trade", None),
             (kr(50.0, locked_up=1, liquidation=True), 60.0, TRADED, None,
              "liquidation_trading_fills")]  # fmt: skip
    for limits, close, status, reason, counted in cases:
        inputs = replace(bar(2, NAN, close, close, status), limits=limits)
        [event] = [e for p, e in step_session(due(50.0, at_close), inputs, at_close).events
                   if p.name == "CLOSE_FILL"]  # fmt: skip
        assert (event.reason, event.counted) == (reason, counted)


def test_limit_block_by_side_tolerance_and_whole_prices() -> None:
    """`_step.limit_block` for a buy, a cover, a sell and a short sale of one name. At the open
    a limit blocks from `U (1 - tol)` and `D (1 + tol)` on (U 13,000, D 7,000, tol 0.005:
    12,935 and 7,035) and the lock flags are not read; at the close the flags are. D = 1,300 x
    0.7 is 909.99... in floats, and a close of 910 is still at it."""
    sides = np.array([Side.BUY, Side.BUY_TO_COVER, Side.SELL, Side.SELL_SHORT], np.int8)
    idx, locked, free = np.zeros(4, np.int32), np.array([1], np.int8), np.array([-1], np.int8)

    def codes(price: float, up: float, down: float, at: At, lock: np.ndarray = free) -> list[int]:
        found = limit_block(sides, idx, np.array([price]), np.array([up]), np.array([down]),
                            lock, lock, at, 0.005)  # fmt: skip
        return [int(x) for x in found]

    assert codes(12_935.0, 13_000.0, 7_000.0, At.OPEN) == [1, 1, 0, 0]
    assert codes(12_930.0, 13_000.0, 7_000.0, At.OPEN, locked) == [0, 0, 0, 0]
    assert codes(7_035.0, 13_000.0, 7_000.0, At.OPEN) == [0, 0, 2, 2]
    assert codes(7_040.0, 13_000.0, 7_000.0, At.OPEN) == [0, 0, 0, 0]
    assert codes(10_000.0, 13_000.0, 7_000.0, At.CLOSE, locked) == [1, 1, 2, 2]
    none = np.array([NAN])
    up, down = limit_prices(none, none, none, np.array([1_300.0]), none, np.array([0.30]),
                            np.array([False]))  # fmt: skip
    assert down[0] < 910.0
    assert codes(910.0, up[0], down[0], At.CLOSE) == [0, 0, 4, 4]


def test_a_buy_at_a_limit_takes_no_cash() -> None:
    """Two buys due at one open with 10,000.00 in cash: 100 of a name opening at U = 65.00,
    blocked, and 150 of one at 50.00, 7,500.00, bought whole; were the blocked buy's 6,500.00
    counted, 5.6.7's allocation would cut the other to 107."""
    state = AccountState.start(2, 1_000_000)
    for i, qty in ((0, 100), (1, 150)):
        state = o.add(state, instrument_idx=i, side=Side.BUY, requested_qty=qty,
                      decision_price=50.0, eligible_from_session=2)  # fmt: skip
    two = np.array([65.0, 50.0])
    none, flag = np.full(2, NAN), np.array([-1, -1], np.int8)  # the second name: no limits
    limits = PriceLimits(none, none, none, np.array([50.0, NAN]), none, np.array([0.30, NAN]),
                         flag, flag, np.zeros(2, np.bool_))  # fmt: skip
    inputs = SessionInputs(2, two, two, two, np.ones(2, np.int64), 2, None,
                           np.zeros(2, np.int8), limits=limits)  # fmt: skip
    result = step_session(state, inputs, SimConfig())
    said = [(e.order_seq, e.kind, e.reason, e.qty) for p, e in result.events if p.name == "OPEN"]
    assert said == [(0, "blocked", "limit_up", 100), (1, "fill", None, 150)]
    assert result.state.cash_minor == 250_000


def test_the_open_tolerance_is_the_knob() -> None:
    """`[execution] kr_limit_tolerance` is read (appendix C, 5.6.5), not refused: an open of
    64.70 with U = 65.00 is blocked at the default 0.005 (from 64.675) and fills at 0."""
    refuse_unapplied(SimConfig(kr_limit_tolerance=0.0))
    near = replace(bar(2, 64.70, 64.70, 64.70), limits=kr(50.0))
    for tol, kind in ((0.005, "blocked"), (0.0, "fill")):
        config = SimConfig(kr_limit_tolerance=tol)
        assert told(step_session(due(50.0, config), near, config))[-1][1] == kind
