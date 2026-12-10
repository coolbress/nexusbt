"""Spec 5.6.7 "Filtering small orders" (T3.25): the small-order threshold and the rebalance band
act on order intents after the target. A new entry, a full exit and a sign change are exempt
(G-59's counter-examples); with the knobs off nothing changes (INV-09); the target is never
changed (INV-08). Every expected quantity is written by hand."""

from __future__ import annotations

import dataclasses
import datetime as dt

import numpy as np
import pytest

import nexusbt.execution._loop as loop
from nexusbt.accounting import AccountState
from nexusbt.contracts import BandModePolicy, Phase, SessionInputs
from nexusbt.execution import SimConfig, step_session
from nexusbt.execution._knobs import refuse_unapplied
from nexusbt.execution._orders import NO_ORDER, Side
from nexusbt.execution._resume import cut, restore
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


def _edge(target: int, held: int, weight: float, band: float, lot: int = 1,
          reserve: float = 0.0) -> tuple[list[int], list[tuple[int, str]]]:  # fmt: skip
    goal, cut = filtered(np.array([target]), np.array([held]), np.array([weight]), V,
                         np.array([PRICE]), np.array([lot]), 0, band=band,
                         cost_reserve_bps=reserve)  # fmt: skip
    return goal.tolist(), cut


def test_band_edge_in_lots_towards_the_target() -> None:
    """#1089 Decisions 1 and 2: the band reads the executable weight `w'`, the reserve taken
    off once, and the edge is rounded to the lot towards the target, never past `T_i`; a short
    is the mirror. Every holding outside the band gets an order towards its target."""
    # Reserve 300 bps, band 2%: w' 0.485, T 485, lower edge 475.3 -> 476: buy 6, never a sell.
    assert _edge(485, 470, 0.5, 0.02, reserve=300) == ([476], [])
    # Lot 100, T 500, edge 475, holding 400: up to the next lot, 500 (buy 100).
    assert _edge(500, 400, 0.5, 0.05, lot=100) == ([500], [])
    # Lot 100, above: edge 525 -> down to 500, which is T.
    assert _edge(500, 600, 0.5, 0.05, lot=100) == ([500], [])
    # Short 560 against -500: the nearer edge by size, -525, not -475; short 440 -> -475.
    assert _edge(-500, -560, -0.5, 0.05) == ([-525], [])
    assert _edge(-500, -440, -0.5, 0.05) == ([-475], [])
    # Inside the band read with w' (0.485 x 2% = 0.0097): 480 is inside, no order.
    assert _edge(485, 480, 0.5, 0.02, reserve=300) == ([480], [(0, "band")])
    # On the edge is inside (5.6.7's <=), though 0.49 - 0.5 is not exactly 0.01 in floats.
    for held in (490, 510):
        assert _edge(500, held, 0.5, 0.02) == ([held], [(0, "band")])
        goal, cut = filtered(np.array([500]), np.array([held]), np.array([0.5]), V,
                             np.array([PRICE]), np.ones(1, np.int64), 0, band=0.02,
                             to_edge=False)  # fmt: skip
        assert (goal.tolist(), cut) == ([held], [(0, "band")])
    # With a lot of 100 the tolerance is the lot rounding's (1e-6 of a lot): an edge 5e-5 of a
    # share past 400 rounds to 400, so 400 is inside, not outside with no order.
    for held in (400, 600):
        assert _edge(500, held, 0.5, 0.1999999, lot=100) == ([held], [(0, "band")])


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
    n = np.full(3, PRICE)
    runs = [step_session(state, SessionInputs(1, n, n, n, lot, 0, np.array(weight)), knobs)
            for knobs in (SimConfig(), SimConfig(band_mode=BandModePolicy.TARGET))]  # fmt: skip
    assert repr(runs[0].events) == repr(runs[1].events)  # the whole event list
    for s, told, _ in (off, moved):
        assert told == []
        for name in ("order_instrument_idx", "order_side", "order_requested_qty", "qty"):
            assert np.array_equal(getattr(s, name), getattr(plain, name)), name
    refuse_unapplied(SimConfig(min_trade_value=1, min_trade_weight=0.01, rebalance_band=0.1,
                               band_mode=BandModePolicy.TARGET))  # applied now: no E18  # fmt: skip


def test_a_cut_after_the_decision_keeps_the_suppressed_name() -> None:
    """A checkpoint cut after the decision (5.6.1) gives back its `order_suppressed` events
    with their name, so a resumed run writes the same `orders.parquet` rows."""
    prices, lot = np.full(2, PRICE), np.ones(2, np.int64)
    inputs = SessionInputs(1, prices, prices, prices, lot, 0, np.array([0.5, 0.5]))
    before = loop.run_phases(loop.Partial(_held(520, 480)), inputs,
                             SimConfig(min_trade_value=300_000), Phase.DECISION)  # fmt: skip
    back = restore(*cut(before, dt.date(2024, 1, 2), ["s"]))
    told = [(e.kind, e.reason, e.instrument_idx) for _, e in back.events]
    assert told == [("order_suppressed", "small", 0), ("order_suppressed", "small", 1)]
    assert repr(back.events) == repr(before.events)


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
