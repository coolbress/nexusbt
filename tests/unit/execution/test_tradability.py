"""Spec 5.6.5 and 5.6.4: a market order does not fill on a bar that is not `traded`, that is
halted all day, or that has no price for its phase (T3.5c, #912). One instrument in cents; a
buy of 100 decided at a close, due the next session. Expected values are written by hand."""

from __future__ import annotations

import datetime as dt
from dataclasses import replace

import numpy as np
import pytest

from nexusbt.accounting import AccountState
from nexusbt.contracts import ExecutionAtPolicy, SessionInputs, SnapshotError
from nexusbt.data._block import OBS_STATUS
from nexusbt.execution import SimConfig, StepResult, step_session
from nexusbt.execution._loop import UNSTATED, UNSTATED_FIX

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
    # No bar at all, and a traded bar without a close for an order at the close: later tickets.
    for config_, inputs in ((config, bar(2, NAN, NAN, 50.0, NO_BAR)),
                            (at_close, bar(2, 50.0, NAN, 50.0))):  # fmt: skip
        with pytest.raises(NotImplementedError, match="an order due without a bar, or at a close"):
            step_session(due(50.0, config_), inputs, config_)
