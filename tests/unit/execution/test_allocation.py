"""Spec 5.6.7 "Buy cash allocation", 5.6.1: what a buy needs is whole minor units, and the
allocation ends within the cash (T3.5d, #913; #875). Expected values are written by hand."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from nexusbt.accounting import AccountState
from nexusbt.contracts import SessionInputs
from nexusbt.execution import SimConfig, _step, step_session
from nexusbt.execution._orders import Side, Status, add

pytestmark = pytest.mark.unit


def allocate(wanted: list[int], prices: list[float], cash: int, unit: int = 0,
             lot: int = 1) -> list[int]:  # fmt: skip
    lots, where = np.full(len(wanted), lot), np.arange(len(wanted), dtype=np.int32)
    got = _step.allocate(np.array(wanted), np.array(prices), lots, where, cash, unit)
    found: list[int] = got.tolist()
    return found


def test_need_in_integer_minor_units_terminates() -> None:
    # One share at 1.005 with a minor unit of 0.01 needs 101, not 100: the entry is rounded
    # once, half up with the tolerance (the float product is 100.49999999999999).
    need = _step.need(np.array([1, 3, 0]), np.array([1.005, 0.4, np.inf]), 2)
    assert need.tolist() == [101, 120, 0]
    assert need.dtype == np.int64
    assert _step.need(np.array([3]), np.array([0.4]), 0).tolist() == [1]  # 1.2 won, once
    # Enough cash: every order whole, and nothing given to one that asked for less.
    assert allocate([600, 200], [10_000.0, 20_000.0], 10_000_000) == [600, 200]
    # Cash 9,999,999 won and 1 share at 10,000,000: k x f = 0.9999999 reads as 1 share within
    # 1e-6 (5.6.1), and step (2) takes it back: cash is not taken below 0.
    assert allocate([1], [10_000_000.0], 9_999_999) == [0]
    # Cash 5,000 won and 2 shares at 10,000: they need 20,000, so k = 0.25 and 0.5 of a share
    # is 0. With 10,000 of cash k = 0.5 buys 1; with 9,999, k x f = 0.9999 is further than
    # 1e-6 from 1 and is 0 in step (1) too. Only the 9,999,999 above reaches step (2).
    assert allocate([2], [10_000.0], 5_000) == [0]
    assert (allocate([2], [10_000.0], 10_000), allocate([2], [10_000.0], 9_999)) == ([1], [0])
    assert allocate([2], [10.0], -5) == [0]  # cash below 0 buys nothing, and it ends
    assert allocate([2, 5], [10_000.0, 20_000.0], 0) == [0, 0]  # no cash, no turn without end
    assert allocate([35], [1_000.0], 20_000, lot=10) == [20]  # a lot of 10: 20, not 19 or 30
    # It ends within the cash whatever the inputs: 300 seeded draws, sub-unit prices included.
    rng = np.random.default_rng(913)
    for _ in range(300):
        n = int(rng.integers(1, 6))
        wanted, prices = rng.integers(1, 50, n), rng.integers(1, 4_000, n) / 1_000
        cash = int(rng.integers(0, 60))
        got = _step.allocate(wanted, prices, np.ones(n, np.int64),
                             np.arange(n, dtype=np.int32), cash, 0)  # fmt: skip
        assert (got >= 0).all()
        assert (got <= wanted).all()
        assert int(_step.need(got, prices, 0).sum()) <= cash
    # Through the loop, the order of 2 that buys nothing is not dropped from the table: its
    # quantity is cancelled for lack of cash and it ends CANCELLED, 2 / 0 / 2 / 0 (5.6.2).
    # Cash 5,000 won, all of it decided at a close of 2,500: 2 shares; the open is 10,000.
    one, close = np.ones(1, np.int64), np.array([2_500.0])
    decided = step_session(AccountState.start(1, 5_000), None,
                           SessionInputs(1, close, close, close, one, 0, np.array([1.0])),
                           SimConfig()).state  # fmt: skip
    assert decided.order_requested_qty.tolist() == [2]
    gap = np.array([10_000.0])
    result = step_session(decided, None, SessionInputs(2, gap, gap, gap, one, 0), SimConfig())
    assert [(p.name, e.kind, e.reason, e.qty, e.status) for p, e in result.events][1:] == [
        ("OPEN", "qty_cancelled", "insufficient_cash", 2, Status.CANCELLED)]  # fmt: skip
    found = [int(getattr(result.state, f"order_{k}_qty")[0])
             for k in ("requested", "filled", "cancelled", "remaining")]  # fmt: skip
    assert (found, result.state.cash_minor, result.state.qty.tolist()) == ([2, 0, 2, 0], 5_000, [0])
    # The loop does not allocate from cash below 0: that block is `blocked(collateral)`'s.
    with pytest.raises(NotImplementedError, match="a buy with cash below 0"):
        step_session(replace(decided, cash_minor=-1), None,
                     SessionInputs(2, gap, gap, gap, one, 0), SimConfig())  # fmt: skip
    # Nor a cover: a short of 10 with no cash and a cover of 10 at 10,000 stops there.
    short = replace(AccountState.start(1, 0), qty=np.array([-10]))
    cover = add(short, instrument_idx=0, side=Side.BUY_TO_COVER, requested_qty=10,
                decision_price=10_000.0, eligible_from_session=2)  # fmt: skip
    with pytest.raises(NotImplementedError, match="a cover beyond the cash"):
        step_session(cover, None, SessionInputs(2, gap, gap, gap, one, 0), SimConfig())
