"""One step of the session simulator, on columns (spec 2.4's seam, 5.6.3).

The functions here take and return only arrays, integer and float scalars and integer codes,
so that another implementation with the same signatures can take their place. The session
loop calls them, phase by phase.
"""

from __future__ import annotations

import numpy as np
import numpy.typing as npt

from nexusbt.accounting import _shares, _state  # modules: an imported function would join it
from nexusbt.execution._orders import OrderType, Side, Status

I8 = npt.NDArray[np.int8]
I32 = npt.NDArray[np.int32]
I64 = npt.NDArray[np.int64]
F64 = npt.NDArray[np.float64]
Flags = npt.NDArray[np.bool_]


def fillable(status: I8, order_type: I8, at: I8, eligible_from: I32, remaining: I64,
             instrument_idx: I32, price: F64, session: int, phase_at: int) -> I64:  # fmt: skip
    """Per order, what a market order fills in the fill phase `phase_at` (the `At` code) of
    `session`: all that remains of an accepted or partly filled order of that phase that is
    eligible and whose instrument has a positive price there, else 0. A halted or missing bar
    has no price. The cash, the volume cap and the sellable quantity do not bound it yet."""
    waiting = (status == Status.ACCEPTED) | (status == Status.PARTIALLY_FILLED)
    market = (order_type == OrderType.MARKET) & (at == phase_at) & (eligible_from <= session)
    at_price = price[instrument_idx]
    priced = np.isfinite(at_price) & (at_price > 0)
    filled: I64 = np.where(waiting & market & priced, remaining, 0)
    return filled


def bar_block(obs_status: I8, halted_full_day: Flags, price: F64) -> I8:
    """Per instrument, what keeps an order from filling at `price` in this session (5.6.5,
    5.6.4), as a code: 0 nothing; 1 `halted`, by the bar's state or the day's flag; 2
    `missing_bar`; 3 `no_trade`; 4 a traded bar without that price, null or 0 or below (4.4:
    read as no price); 5 a bar that states no state, or a code this does not know; 6 no bar. A
    state is read before a price, so a `no_trade` bar with a close blocks; a bar without a
    state before the day's flag; the flag before `missing` and `no_trade`."""
    priced = np.isfinite(price) & (price > 0)
    unstated = (obs_status < -1) | (obs_status > 3)
    states = [unstated, obs_status == -1, (obs_status == 2) | halted_full_day,
              obs_status == 3, obs_status == 1, ~priced]  # fmt: skip
    code: I8 = np.select(states, [5, 6, 1, 2, 3, 4], 0).astype(np.int8)
    return code


def fill_order(side: I8, purpose: I8, instrument_idx: I32) -> I64:
    """The orders' rows in the order a fill phase takes them (5.6.3 (2)): long sells, covers,
    short sales, long buys; within a group exit orders first, then by instrument: its position
    in the market block, which is the sort position of its `instrument_id` (5.6.1's state)."""
    group = np.zeros(len(side), np.int64)
    for rank, code in enumerate((Side.SELL, Side.BUY_TO_COVER, Side.SELL_SHORT, Side.BUY)):
        group[side == code] = rank
    rows: I64 = np.lexsort((instrument_idx, -purpose.astype(np.int64), group))
    return rows


def need(qty: I64, price: F64, minor_unit: int) -> I64:
    """`need_i(q) = round_minor(q x O_i)` in minor units, each an entry rounded once (5.6.7,
    5.6.1); the cost components of the formula are 0 until costs are built. One share at 1.005
    with a minor unit of 0.01 needs 101, not 100."""
    read: F64 = np.where(qty > 0, price, 0.0)
    amount: F64 = qty * read * 10.0**minor_unit
    return _state.round_minor(amount)


def allocate(fillable_qty: I64, price: F64, lot: I64, instrument_idx: I32, cash_minor: int,
             minor_unit: int) -> I64:  # fmt: skip
    """5.6.7's buy cash allocation, per buy candidate (its fillable quantity `f_i`, its fill
    price and its lot): (1) `k = min(1, cash / sum need_i(f_i))` and `q_i = floor_lot(k x f_i)`;
    (2) while `sum need_i(q_i)` is above the cash, the candidate with the highest fill ratio
    `q_i / f_i`, the lowest instrument on a tie, gives up one lot. The cash left is not spent
    on another share. It ends: each turn takes a lot away, and no share needs no cash; cash
    below 0 buys nothing."""
    cash = max(cash_minor, 0)
    total = int(need(fillable_qty, price, minor_unit).sum())
    k = min(1.0, cash / total) if total else 1.0
    scaled: F64 = k * fillable_qty.astype(np.float64)
    qty = _shares.floor_lot(scaled, lot)
    while int(need(qty, price, minor_unit).sum()) > cash:
        ratio = np.where(qty > 0, qty / np.maximum(fillable_qty, 1), -1.0)
        first = np.lexsort((instrument_idx, -ratio))[0]
        qty[first] -= lot[first]
    return qty


def cash_amounts(side: I8, qty: I64, price: F64, minor_unit: int) -> I64:
    """Each fill's cash entry in minor units, rounded once: quantity x raw price, a debit for
    a buy or a cover and a credit for a sell or a short sale; 0 where nothing fills, whatever
    the price cell holds. No cost is in it."""
    sign = np.where((side == Side.BUY) | (side == Side.BUY_TO_COVER), -1.0, 1.0)
    read: F64 = np.where(qty > 0, price, 0.0)  # 0 x infinity is not a number, and warns
    amount: F64 = sign * qty * read * 10.0**minor_unit
    return _state.round_minor(amount)
