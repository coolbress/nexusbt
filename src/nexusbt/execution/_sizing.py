"""Order quantities fixed at the decision (spec 5.6.7, "Quantities fixed at the decision").

The target share count comes from the decision's own values (INV-01): the sleeve's
`decision_value`, the final weights and the raw closes of the decision row. The order is the
target minus the holding; once in the table its quantity is not matched again while it waits.
The small-order filter and the band (`filtered`) move the quantity an intent trades to, never
the target. The cash allocation at the fill is not here.
"""

from __future__ import annotations

import numpy as np

from nexusbt.accounting import AccountState
from nexusbt.accounting._shares import WHOLE_TOLERANCE, floor_lot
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


#: An order within this of an integer is that integer (zipline 3.2.1's `round_if_near_integer`)
NEAR_INTEGER = 1e-4


def truncated_shares(weight: F64, value_minor: int, price: F64, held: I64, minor_unit: int,
                     cost_reserve_bps: float = 0.0) -> I64:  # fmt: skip
    """The `zipline` preset's target (5.6.15, `sizing_rounding = "trunc_toward_zero"`): the
    holding plus the order. The order is the target `sign(w_i) x |w'_i| x V / P_i`, kept as a
    fraction, minus the holding `held`, taken as the nearest integer when it is within
    `NEAR_INTEGER` of one and otherwise truncated toward 0 (decision 2026-12-05, #924). No lot,
    and not `floor_lot`'s tolerance."""
    wanted = np.zeros(len(weight))
    wanted[weight != 0] = _unrounded(weight, value_minor, price, minor_unit, cost_reserve_bps)
    order = np.sign(weight) * wanted - held
    near = np.round(order)
    order = np.where(np.abs(order - near) <= NEAR_INTEGER, near, np.trunc(order))
    target: I64 = held + order.astype(np.int64)
    return target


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


def filtered(target: I64, held: I64, weight: F64, value_minor: int, price: F64, lot: I64,
             minor_unit: int, *, min_value: float = 0.0, min_weight: float = 0.0,
             band: float | None = None, to_edge: bool = True,
             cost_reserve_bps: float = 0.0) -> tuple[I64, list[tuple[int, str]]]:  # fmt: skip
    """5.6.7 "Filtering small orders": the quantity each name is traded to, and the names
    whose intent is not made, `(position, "small" | "band")` in position order. Only a name
    held and in the target with the same sign is filtered: a new entry, a full exit and a
    sign change trade to `target` whatever their size. (a) `|T_i - q_i| x P_i` below
    `max(min_value, min_weight x V)` is `small`; else (b), with `band`, `|w_held - w'| <=
    band x |w'|` is `band`, `w'` the executable weight `T_i` is made from (the reserve taken
    off once). Outside it `to_edge` trades to the nearer edge `w' x (1 +- band) x V / P`, in
    whole lots rounded towards the target and never past `T_i`, so a holding outside the band
    always has an order (#1089 Decisions 1 to 3). `target` itself is not changed (INV-08);
    with every knob off the result is `target`."""
    goal = target.copy()
    suppressed: list[tuple[int, str]] = []
    if min_value <= 0 and min_weight <= 0 and band is None:
        return goal, suppressed
    v = value_minor / 10.0**minor_unit
    floor_value = max(min_value, min_weight * v)
    kept = (held != 0) & (np.sign(held) == np.sign(target)) & (target != held)
    for i in (int(k) for k in np.flatnonzero(kept)):
        # |w'| and |w_held| as shares (same sign, compared by size): a holding on the edge is
        # inside the band, within the whole-share tolerance (0.49 - 0.5 is not exactly 0.01).
        wanted = abs(weight[i]) * (1 - cost_reserve_bps / 1e4) * v / price[i]
        size = abs(int(held[i]))
        if abs(int(target[i]) - int(held[i])) * price[i] < floor_value:
            goal[i], why = held[i], "small"
        elif band is None:
            continue
        elif abs(size - wanted) <= band * wanted + WHOLE_TOLERANCE * int(lot[i]):  # floor_lot's
            goal[i], why = held[i], "band"
        else:
            if to_edge:
                over = size > wanted
                edge = np.array([wanted * (1 + band if over else 1 - band)])
                step = lot[i : i + 1]
                shares = int((floor_lot(edge, step) if over else -floor_lot(-edge, step))[0])
                far = abs(int(target[i]))
                goal[i] = np.sign(target[i]) * (max(shares, far) if over else min(shares, far))
            continue
        suppressed.append((i, why))
    return goal, suppressed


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
