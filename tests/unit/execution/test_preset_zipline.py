"""Spec 5.6.15's `zipline` preset in the session loop (T3.15a, #923): the fill's price, the
quantity's truncation and negative cash. Two instruments X and Y in won; every expected number is
written by hand from 5.6.15's table."""

from __future__ import annotations

import numpy as np
import pytest

from nexusbt.accounting import AccountState
from nexusbt.contracts import ExecutionAtPolicy, Phase, SessionInputs
from nexusbt.execution import SimConfig, StepResult, step_session
from nexusbt.execution._sizing import target_shares, truncated_shares

pytestmark = pytest.mark.unit
#: The preset's knobs this file reads: the close fill, 5 bp, `int()` and cash below 0.
ZIPLINE = SimConfig(at=ExecutionAtPolicy.CLOSE, slippage_bps=5.0,
                    sizing_rounding="trunc_toward_zero", cash_negative_allowed=True)  # fmt: skip


def session(n: int, opens: list[float], closes: list[float],
            weight: list[float] | None = None) -> SessionInputs:  # fmt: skip
    target = None if weight is None else np.array(weight)
    return SessionInputs(n, np.array(opens), np.array(closes), np.array(closes),
                         np.ones(2, np.int64), 0, target)  # fmt: skip


def fills(result: StepResult) -> list[tuple[Phase, int, float, int]]:
    return [(p, e.qty, round(e.price, 6), e.cash_minor)
            for p, e in result.events if e.kind == "fill"]  # fmt: skip


def test_a_decision_fills_at_the_next_sessions_close_with_5bp() -> None:
    # D: close 100, half of 1,000,000 won: int(500,000 / 100) = 5,000 shares.
    d = step_session(AccountState.start(2, 1_000_000),
                     session(1, [100, 50], [100, 50], [0.5, 0]), ZIPLINE)  # fmt: skip
    assert fills(d) == []  # not at D's close
    # D+1: open 90, close 120. The buy fills at 120 x 1.0005, the quantity D's, not re-sized.
    next_ = step_session(d.state, session(2, [90, 50], [120, 50]), ZIPLINE)
    assert fills(next_) == [(Phase.CLOSE_FILL, 5_000, 120.06, -600_300)]
    assert next_.state.cash_minor == 399_700


def test_quantity_is_cut_toward_zero_at_the_decisions_close() -> None:
    # 500,000 / 300 = 1,666.67 -> 1,666; a short target toward 0 too, -1,666.
    weight, price = np.array([0.5, -0.5]), np.array([300.0, 300.0])
    assert truncated_shares(weight, 1_000_000, price, 0).tolist() == [1_666, -1_666]
    # `int()` as written: 0.57 x 100,000 / 1,000 = 56.99999999999999 is 56, where
    # `floor_lot`'s tolerance (5.6.1), the default, gives 57.
    weight, price = np.array([0.57, 0]), np.array([1_000.0, 1_000.0])
    lot = np.ones(2, np.int64)
    floored = target_shares(weight, 100_000, price, lot, 0)
    cut = truncated_shares(weight, 100_000, price, 0)
    assert (cut.tolist(), floored.tolist()) == ([56, 0], [57, 0])
    # In the loop: the order carries the cut quantity.
    d = step_session(AccountState.start(2, 1_000_000),
                     session(1, [300, 50], [300, 50], [0.5, 0]), ZIPLINE)  # fmt: skip
    assert d.state.order_requested_qty.tolist() == [1_666]


def test_cash_below_zero_cuts_no_order() -> None:
    # All of 1,000,000 won at 100: 10,000 shares. The close is then 120: 1,200,600 is taken.
    d = step_session(AccountState.start(2, 1_000_000),
                     session(1, [100, 50], [100, 50], [1.0, 0]), ZIPLINE)  # fmt: skip
    half = session(2, [100, 50], [120, 50], [0.5, 0.5])
    one = step_session(d.state, half, ZIPLINE)
    assert fills(one) == [(Phase.CLOSE_FILL, 10_000, 120.06, -1_200_600)]
    assert [e.kind for _, e in one.events] == ["ACCEPTED", "fill"]
    assert (one.state.cash_minor, one.value_minor) == (-200_600, 999_400)
    # V = 999,400: X int(499,700 / 120) = 4,164, Y int(499,700 / 50) = 9,994. The sell fills at
    # 120 x 0.9995; the buy at 60 x 1.0005, in full though the cash does not cover it.
    two = step_session(one.state, session(3, [100, 50], [120, 60]), ZIPLINE)
    assert fills(two) == [(Phase.CLOSE_FILL, 5_836, 119.94, 699_970),
                          (Phase.CLOSE_FILL, 9_994, 60.03, -599_940)]  # fmt: skip
    assert two.state.cash_minor == -100_570
    # A buy with cash already below 0 and no sale before it: X stays at 10,000
    # (int(1.2008 x 999,400 / 120)), Y is int(0.1 x 999,400 / 50) = 1,998.
    more = step_session(d.state, session(2, [100, 50], [120, 50], [1.2008, 0.1]), ZIPLINE)
    assert more.state.cash_minor == -200_600
    bought = step_session(more.state, session(3, [100, 50], [120, 60]), ZIPLINE)
    assert fills(bought) == [(Phase.CLOSE_FILL, 1_998, 60.03, -119_940)]
    assert bought.state.cash_minor == -320_540


def test_an_unknown_rounding_is_refused() -> None:
    with pytest.raises(ValueError, match="sizing_rounding is 'nearest'"):
        SimConfig(sizing_rounding="nearest")
