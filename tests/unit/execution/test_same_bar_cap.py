"""Spec 5.6.15's volume cap of the `zipline` preset (#1171): 10% of the bar's volume, shared by
every order on the instrument in the order they were placed, buys and sales alike, the rest
carried over with no expiry. zipline 3.2.1's `FixedBasisPointsSlippage.process_order` takes
`int(0.1 x volume)` less what the bar already filled, and `SlippageModel.simulate` walks an
instrument's open orders in the order they were placed. Every expected number is written by
hand from those two."""

from __future__ import annotations

import math
from dataclasses import replace

import numpy as np
import pytest

from nexusbt.accounting import AccountState
from nexusbt.contracts import ExecutionAtPolicy, SessionInputs
from nexusbt.execution import SimConfig, StepResult, _step, step_session
from nexusbt.execution import _orders as o
from nexusbt.execution._orders import Side, Status

pytestmark = pytest.mark.unit
#: The preset's knobs the cap reads beside the close fill: no expiry, 10% of the bar.
PRESET = SimConfig(at=ExecutionAtPolicy.CLOSE, slippage_bps=5.0,
                   sizing_rounding="trunc_toward_zero", cash_negative_allowed=True,
                   tradability_rules="zero_volume_only", capacity_basis="same_bar_volume",
                   max_participation=0.10, max_age_sessions=None)  # fmt: skip


def _cap(qty: list[int], volume: float, order: list[int] | None = None,
         instrument: list[int] | None = None) -> tuple[list[int], list[int]]:  # fmt: skip
    """`_step.bar_cap` at 10%, the orders on instrument 0 unless given, in `order`."""
    n = len(qty)
    took, why = _step.bar_cap(
        np.array(qty, np.int64), np.zeros(n, np.int32) if instrument is None
        else np.array(instrument, np.int32),
        np.arange(n, dtype=np.int64) if order is None else np.array(order, np.int64),
        np.array([volume, 1_000.0]), 0.10,
    )  # fmt: skip
    return took.tolist(), why.tolist()


def test_the_bars_tenth_is_shared_in_the_order_placed() -> None:
    # Volume 1,000: 100 shares between the two orders, the first placed first: 80, then 20 of
    # the second's 70 (`bar_volume`, 2); not 100 each.
    assert _cap([80, 70], 1_000.0) == ([80, 20], [0, 2])
    # Placed the other way round, the 70 goes first: 70, then 30 of the 80.
    assert _cap([80, 70], 1_000.0, order=[1, 0]) == ([30, 70], [2, 0])
    # Another instrument has its own 100.
    assert _cap([80, 70], 1_000.0, instrument=[0, 1]) == ([80, 70], [0, 0])
    # int(0.1 x 9) = 0: nothing fills, the order is held back by the bar.
    assert _cap([5], 9.0) == ([0], [2])
    # int(0.1 x 20,000) = 2,000 of 5,000; within the cap, whole and with no reason.
    assert _cap([5_000], 20_000.0) == ([2_000], [2])
    assert _cap([100], 1_000.0) == ([100], [0])
    # No volume to take a tenth of: none fills, `capacity_unknown` (3), as 5.6.6's own cap.
    assert _cap([100], math.nan) == ([0], [3])


def _placed(*orders: tuple[Side, int]) -> AccountState:
    """Orders on X at the close, due from session 1, in the order given; 1,000 X held, so a
    sale has shares to sell."""
    held = np.array([1_000], np.int64)
    state = replace(AccountState.start(1, 100_000_000), qty=held, sellable_qty=held)
    for side, qty in orders:
        state = o.add(state, instrument_idx=0, side=side, requested_qty=qty,
                      decision_price=100.0, at=o.At.CLOSE, eligible_from_session=1)  # fmt: skip
    return state


def _bar(n: int, volume: float) -> SessionInputs:
    price = np.array([100.0])
    return SessionInputs(n, price, price, price, np.ones(1, np.int64), 0, None,
                         np.zeros(1, np.int8), volume=np.array([volume]))  # fmt: skip


def _said(result: StepResult) -> list[tuple[str, str | None, int]]:
    return [(e.kind, e.reason, e.qty) for _, e in result.events if e.kind != "ACCEPTED"]


def test_a_buy_fills_a_tenth_of_the_bar_and_carries_the_rest() -> None:
    # 5.6.15: a buy of 5,000 on a bar of 20,000 fills 2,000; 3,000 carry over, still open.
    result = step_session(_placed((Side.BUY, 5_000)), _bar(1, 20_000.0), PRESET)
    assert _said(result) == [("fill", None, 2_000), ("blocked", "capacity", 3_000)]
    fill = next(e for _, e in result.events if e.kind == "fill")
    assert fill.capacity_bound_reason == "bar_volume"
    assert o.quantities(result.state, 0) == (5_000, 2_000, 0, 3_000)
    assert Status(result.state.order_status[0]) is Status.PARTIALLY_FILLED


def test_buys_and_sales_share_one_cap_in_the_order_placed() -> None:
    # Volume 1,000: a sale of 60 placed before a buy of 80 takes 60 of the 100 first; the buy
    # fills 40 and carries 40 (zipline counts `abs(amount)` of both sides against the bar).
    result = step_session(_placed((Side.SELL, 60), (Side.BUY, 80)), _bar(1, 1_000.0), PRESET)
    assert sorted(_said(result)) == [("blocked", "capacity", 40), ("fill", None, 40),
                                     ("fill", None, 60)]  # fmt: skip
    assert o.quantities(result.state, 0) == (60, 60, 0, 0)
    assert o.quantities(result.state, 1) == (80, 40, 0, 40)


def test_the_rest_fills_on_later_bars_until_done_and_is_never_cancelled() -> None:
    # A buy of 300 on bars of 1,000, then 9 (int(0.9) = 0), then 0 (no trade), then 1,000,
    # then 10,000: 100, 0, 0, 100, and the last 100 alone, not 300 again. Never cancelled.
    state, filled = _placed((Side.BUY, 300)), []
    for n, volume in enumerate((1_000.0, 9.0, 0.0, 1_000.0, 10_000.0), start=1):
        result = step_session(state, _bar(n, volume), PRESET)
        state = result.state
        filled.append(sum(e.qty for _, e in result.events if e.kind == "fill"))
        assert not [e for _, e in result.events if e.kind in ("CANCELLED", "EXPIRED")]
        if n in (2, 3):  # held back by the bar's tenth, then by a bar with no volume
            assert _said(result) == [("blocked", "capacity" if n == 2 else "no_trade", 200)]
    assert filled == [100, 0, 0, 100, 100]
    assert o.quantities(state, 0) == (300, 300, 0, 0)
    assert Status(state.order_status[0]) is Status.FILLED


def test_a_priced_bar_with_no_volume_fills_nothing_and_carries() -> None:
    # #1171 Decisions, 2: a buy of 1,000 due on a bar with a close and no volume value fills 0
    # that bar, `blocked(capacity_unknown)`, not `no_trade`, still open; the next bar, volume
    # 20,000, fills it whole (2,000 is its tenth).
    first = step_session(_placed((Side.BUY, 1_000)), _bar(1, math.nan), PRESET)
    assert _said(first) == [("blocked", "capacity_unknown", 1_000)]
    assert first.state.cash_minor == 100_000_000
    assert Status(first.state.order_status[0]) is Status.ACCEPTED
    then = step_session(first.state, _bar(2, 20_000.0), PRESET)
    assert _said(then) == [("fill", None, 1_000)]
    assert o.quantities(then.state, 0) == (1_000, 1_000, 0, 0)


def test_the_default_cap_is_not_the_presets() -> None:
    # The same bar under the default `lagged_adv` and no ADV given: no cap acts (#1087).
    default = replace(PRESET, capacity_basis="lagged_adv")
    result = step_session(_placed((Side.BUY, 5_000)), _bar(1, 20_000.0), default)
    assert _said(result) == [("fill", None, 5_000)]
