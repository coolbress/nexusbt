"""Spec 5.6.7 "Filtering small orders" (T3.25): the small-order threshold and the rebalance band
act on order intents after the target. A new entry, a full exit and a sign change are exempt
(G-59's counter-examples); with the knobs off nothing changes (INV-09); the target is never
changed (INV-08). Every expected quantity is written by hand."""

from __future__ import annotations

import dataclasses

import numpy as np
import pytest

from nexusbt.accounting import AccountState
from nexusbt.contracts import BandModePolicy, SessionInputs
from nexusbt.execution import SimConfig, step_session
from nexusbt.execution._knobs import refuse_unapplied
from nexusbt.execution._orders import NO_ORDER, Side
from nexusbt.execution._sizing import filtered, order_legs, place, target_shares

pytestmark = pytest.mark.unit

PRICE = 10_000.0  # won, every name's
V = 10_000_000  # won: 1,000 shares at PRICE


def _held(*qty: int) -> AccountState:
    """A sleeve holding `qty` shares at PRICE, with the cash that makes it worth V."""
    held = np.array(qty, np.int64)
    start = AccountState.start(len(qty), V - int(held.sum()) * int(PRICE))
    return dataclasses.replace(start, qty=held, sellable_qty=held.copy())


def _decide(state: AccountState, weight: list[float], config: SimConfig) -> tuple[
        AccountState, list[tuple[int, str | None]], list[tuple[int, Side, int]]]:  # fmt: skip
    """The decision of one session at PRICE: its state, its `order_suppressed` events as
    (name, reason) and its new orders as (name, side, quantity)."""
    n = len(weight)
    prices = np.full(n, PRICE)
    inputs = SessionInputs(1, prices, prices, prices, np.ones(n, np.int64), 0, np.array(weight))
    result = step_session(state, inputs, config)
    s, before = result.state, len(state.order_seq)
    cut = [(e.instrument_idx, e.reason) for _, e in result.events if e.kind == "order_suppressed"]
    assert all(e.order_seq == NO_ORDER for _, e in result.events if e.kind == "order_suppressed")
    made = [(int(s.order_instrument_idx[k]), Side(int(s.order_side[k])),
             int(s.order_requested_qty[k])) for k in range(before, len(s.order_seq))]  # fmt: skip
    return s, [(int(i), why) for i, why in cut if i is not None], made


def test_entries_and_exits_exempt() -> None:
    """A threshold no trade reaches and the widest band suppress every held, same-sign
    rebalance, and still a new entry (C: 0 -> 10), a full exit (D: 5 -> 0) and a sign change
    (E: 5 -> -5, two orders) are made as they are, whatever their size."""
    target = np.array([500, 10, 0, -5, 490])  # A rebalance, C entry, D exit, E flip, B rebalance
    held = np.array([520, 0, 5, 5, 470])
    weight = np.array([0.5, 0.01, 0.0, -0.005, 0.49])
    prices, lot = np.full(5, PRICE), np.ones(5, np.int64)
    for knobs, why in (({"min_value": 1e12}, "small"), ({"min_weight": 0.1}, "small"),
                       ({"band": 1.0}, "band")):  # fmt: skip
        goal, cut = filtered(target, held, weight, V, prices, lot, 0, **knobs)  # type: ignore[arg-type]
        assert goal.tolist() == [520, 10, 0, -5, 470]
        assert cut == [(0, why), (4, why)]
        assert order_legs(goal, held) == [(2, Side.SELL, 5), (3, Side.SELL, 5),
                                          (3, Side.SELL_SHORT, 5), (1, Side.BUY, 10)]  # fmt: skip
    # Through the loop's decision (long-only): the entry and the exit are ordered, the held
    # rebalance worth 200,000 won is not, and it is the decision's event of that name.
    _, told, made = _decide(_held(520, 0, 5), [0.5, 0.01, 0.0], SimConfig(min_trade_value=300_000))
    assert told == [(0, "small")]
    assert made == [(2, Side.SELL, 5), (1, Side.BUY, 10)]


def test_band_on_a_short_holding_trades_to_its_nearer_edge() -> None:
    """The band's edge is the nearer side by size: short 560 against a target of -500 goes to
    -525 (`w x (1 + b)`), not to -475."""
    goal, cut = filtered(np.array([-500]), np.array([-560]), np.array([-0.5]), V,
                         np.array([PRICE]), np.ones(1, np.int64), 0, band=0.05)  # fmt: skip
    assert (goal.tolist(), cut) == ([-525], [])


def test_default_off_identical() -> None:
    """INV-09: with the four knobs at their defaults, and with `band_mode` alone moved (no
    band to apply it to), a run's states and events are those of a decision with no filter:
    the order table is `place` of the unfiltered target, and no event is added."""
    state = _held(520, 470, 5)
    weight = [0.5, 0.49, 0.01]
    off = _decide(state, weight, SimConfig())
    moved = _decide(state, weight, SimConfig(band_mode=BandModePolicy.TARGET, min_trade_value=0))
    prices, lot = np.full(3, PRICE), np.ones(3, np.int64)
    plain = place(state, target_shares(np.array(weight), V, prices, lot, 0), prices, 2)
    for s, cut, _ in (off, moved):
        assert cut == []
        for name in ("order_instrument_idx", "order_side", "order_requested_qty", "qty"):
            assert np.array_equal(getattr(s, name), getattr(plain, name)), name
    refuse_unapplied(SimConfig(min_trade_value=1, min_trade_weight=0.01, rebalance_band=0.1,
                               band_mode=BandModePolicy.TARGET))  # applied now: no E18  # fmt: skip


def test_targets_unchanged() -> None:
    """INV-08: the filter acts on order intents, after the canonical target: the decision's
    weights and the target share count it is given are left as they were, whichever knob
    holds an intent back."""
    weight = np.array([0.5, 0.5])
    given = weight.copy()
    prices, lot = np.full(2, PRICE), np.ones(2, np.int64)
    target = target_shares(weight, V, prices, lot, 0)
    sized = target.copy()
    goal, cut = filtered(target, np.array([520, 440]), weight, V, prices, lot, 0, band=0.05)
    assert (goal.tolist(), cut) == ([520, 475], [(0, "band")])
    assert np.array_equal(target, sized)
    assert np.array_equal(weight, given)
    inputs = SessionInputs(1, prices, prices, prices, lot, 0, weight)
    step_session(_held(520, 440), inputs, SimConfig(rebalance_band=0.05))
    assert np.array_equal(weight, given)
