"""Spec 5.6.4, INV-01: a market order `at=open` fills at the next session's raw open, in that
session's open phase, whatever the session's close turns out to be (T3.5c, #912; #875). One
instrument in cents; expected values are written by hand."""

from __future__ import annotations

import numpy as np
import pytest

from nexusbt.accounting import AccountState
from nexusbt.contracts import Phase, SessionInputs
from nexusbt.execution import SimConfig, step_session

pytestmark = pytest.mark.unit


def bar(n: int, open_: float, close: float, weight: float | None = None) -> SessionInputs:
    target = None if weight is None else np.array([weight])
    return SessionInputs(n, np.array([open_]), np.array([close]), np.array([close]),
                         np.ones(1, np.int64), 2, target)  # fmt: skip


def test_open_fill_ignores_the_same_sessions_close() -> None:
    config = SimConfig()
    # 10,100.00 in cash, half of it decided at a close of 100.00: a buy of 50 (50.5 rounded
    # down). The next session opens at 101.00 and closes at 90.00, or at 150.00.
    start = AccountState.start(1, 1_010_000)
    decided = step_session(start, None, bar(1, 100.0, 100.0, weight=0.5), config).state
    assert decided.order_requested_qty.tolist() == [50]
    for close in (90.0, 150.0):
        result = step_session(decided, None, bar(2, 101.0, close), config)
        phase, event = result.events[-1]
        assert (phase, event.kind, event.qty) == (Phase.OPEN, "fill", 50)
        assert (event.price, event.cash_minor) == (101.0, -505_000)  # 50 x 101.00
        assert result.after[Phase.OPEN].cash_minor == 505_000
        assert result.state.qty.tolist() == [50]
    # Decided at a close of 50.00, the next open 52.00: the fill is at 52.00 in the open phase
    # of that session, not at the decision's price and not in the decision's session.
    start = AccountState.start(1, 1_000_000)
    first = step_session(start, None, bar(1, 50.0, 50.0, weight=0.5), config)
    assert (first.events, first.state.order_decision_price.tolist()) == ((), [50.0])
    assert first.state.cash_minor == 1_000_000
    second = step_session(first.state, None, bar(2, 52.0, 53.0), config)
    phase, event = second.events[-1]
    assert (phase, event.kind, event.qty, event.price) == (Phase.OPEN, "fill", 100, 52.0)
    assert (event.cash_minor, second.state.cash_minor) == (-520_000, 480_000)  # 100 x 52.00
