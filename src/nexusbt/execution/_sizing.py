"""Order quantities fixed at the decision (spec 5.6.7, "Quantities fixed at the decision").

The target share count comes from the decision's own values (INV-01): the sleeve's
`decision_value`, the final weights and the raw closes of the decision row. The order is the
target minus the holding; once in the table its quantity is not matched again while it waits.
The small-order filter, the band and the cash allocation at the fill are not here.
"""

from __future__ import annotations

import numpy as np

from nexusbt.accounting import AccountState
from nexusbt.accounting._shares import floor_lot
from nexusbt.accounting._state import F64, I64
from nexusbt.execution._orders import Side, add


def target_shares(weight: F64, value_minor: int, price: F64, lot: I64, minor_unit: int,
                  cost_reserve_bps: float = 0.0) -> I64:  # fmt: skip
    """`T_i = sign(w_i) x floor_lot(|w'_i| x V / P_i)`, signed, with the executable weight
    `w'_i = w_i x (1 - cost_reserve_bps / 1e4)`. `value_minor` is V in minor units and `price`
    the raw price in the currency's own unit. An instrument with weight 0 has target 0 whatever
    its price cell holds. A V of 0 or below, a weight that is not a number, or a target without a
    positive price, is an engine bug: the ruin check and the stale valuation price come first."""
    shares = _unrounded(weight, value_minor, price, minor_unit, cost_reserve_bps)
    return _signed(weight, floor_lot(shares, lot[weight != 0]))


def truncated_shares(weight: F64, value_minor: int, price: F64, minor_unit: int,
                     cost_reserve_bps: float = 0.0) -> I64:  # fmt: skip
    """The `zipline` preset's quantity (5.6.15, `sizing_rounding = "trunc_toward_zero"`):
    `sign(w_i) x int(|w'_i| x V / P_i)`, the rest as `target_shares` but with no lot and no
    tolerance of `floor_lot`."""
    shares = _unrounded(weight, value_minor, price, minor_unit, cost_reserve_bps)
    return _signed(weight, shares.astype(np.int64))


def _signed(weight: F64, shares: I64) -> I64:
    """`shares`, one per weight that is not 0, each with its weight's sign; 0 elsewhere."""
    target = np.zeros(len(weight), np.int64)
    target[weight != 0] = np.sign(weight[weight != 0]).astype(np.int64) * shares
    return target


def _unrounded(weight: F64, value_minor: int, price: F64, minor_unit: int,
               cost_reserve_bps: float) -> F64:  # fmt: skip
    """`|w'_i| x V / P_i`, one per weight that is not 0."""
    wanted = weight != 0
    known = bool(np.isfinite(weight).all() and (price[wanted] > 0).all())
    if wanted.any() and (value_minor <= 0 or not known):
        raise AssertionError(f"sizing needs V > 0, a weight and a positive price: V {value_minor}")
    money = np.abs(weight[wanted]) * (1 - cost_reserve_bps / 1e4) * value_minor / 10.0**minor_unit
    shares: F64 = money / price[wanted]
    return shares


def order_legs(target: I64, held: I64) -> list[tuple[int, Side, int]]:
    """`delta_i = T_i - q_i` as (instrument, side, quantity): none where it is 0, and two where
    it crosses the holding's sign (the reducing one and the opening one). In the order of
    5.6.3's four groups (long sells, covers, short sales, long buys), then by instrument."""
    long_t, long_q = np.maximum(target, 0), np.maximum(held, 0)
    short_t, short_q = np.maximum(-target, 0), np.maximum(-held, 0)
    by_side = {Side.SELL: long_q - long_t, Side.BUY_TO_COVER: short_q - short_t,
               Side.SELL_SHORT: short_t - short_q, Side.BUY: long_t - long_q}  # fmt: skip
    return [(int(i), side, int(qty[i])) for side, qty in by_side.items()
            for i in np.flatnonzero(qty > 0)]  # fmt: skip


def place(state: AccountState, target: I64, price: F64, eligible_from: int,
          **cells: int) -> AccountState:  # fmt: skip
    """The table with the decision's rebalance orders, `NEW`: one market order per leg of
    `order_legs`, eligible from the session `eligible_from`, each carrying the price it was
    sized with as `decision_price` (5.6.2). `cells` are the cells every one of them takes,
    such as `at`, `tif` and `max_age_sessions`."""
    for i, side, qty in order_legs(target, state.qty):
        state = add(state, instrument_idx=i, side=side, requested_qty=qty, **cells,
                    decision_price=price[i], eligible_from_session=eligible_from)  # fmt: skip
    return state
