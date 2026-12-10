"""One step of the session simulator, on columns (spec 2.4's seam, 5.6.3).

The functions here take and return only arrays, integer and float scalars and integer codes,
so that another implementation with the same signatures can take their place. The session
loop calls them, phase by phase.
"""

from __future__ import annotations

import numpy as np
import numpy.typing as npt

from nexusbt.accounting import _shares, _state  # modules: an imported function would join it
from nexusbt.execution._orders import At, OrderType, Side, Status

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


def limit_prices(up_price: F64, down_price: F64, ratio: F64, reference: F64,
                 previous_close: F64, pack_ratio: F64,
                 liquidation: Flags) -> tuple[F64, F64]:  # fmt: skip
    """Per instrument, the upper and lower price limits U and D of 5.6.5 (NaN: none): the
    given limit price, else `ref x (1 +/- pct)` with `ref` the reference price, else the
    previous close, and `pct` the given ratio, else the pack's. A session of liquidation
    trading has none. Not snapped to the price grid (5.6.4a, T3.24)."""
    ref = np.where(np.isnan(reference), previous_close, reference)
    pct = np.where(np.isnan(ratio), pack_ratio, ratio)
    up = np.where(np.isnan(up_price), ref * (1 + pct), up_price)
    down = np.where(np.isnan(down_price), ref * (1 - pct), down_price)
    none = np.full(len(up), np.nan)
    return np.where(liquidation, none, up), np.where(liquidation, none, down)


def limit_block(side: I8, instrument_idx: I32, price: F64, up: F64, down: F64, locked_up: I8,
                locked_down: I8, phase_at: int, tol: float) -> I8:  # fmt: skip
    """Per order, what keeps it from filling at `price` in the fill phase `phase_at` by the
    price limits of 5.6.5, as a code: 0 nothing; 1 `limit_up`, a buy or a cover; 2
    `limit_down`, a sell or a short sale; 3 and 4 the same where the close at the limit stands
    for a lock flag the row does not give, which `limit_close_blocks` counts. At the open, an
    open near the limit, `O >= U (1 - tol)` or `O <= D (1 + tol)`; at the close, the lock flag,
    else `C >= U` or `C <= D`. A NaN limit blocks nothing. A computed limit off a whole price
    by float error (1,300 x 0.7 = 909.99...) still meets the price at it: each comparison
    leaves 1e-9 of the limit to the blocked side, 5.6.4a's margin for a whole unit."""
    p, u, d = price[instrument_idx], up[instrument_idx], down[instrument_idx]
    buys = (side == Side.BUY) | (side == Side.BUY_TO_COVER)
    if phase_at == At.OPEN:
        u, d = u * (1 - tol), d * (1 + tol)
    high, low = p >= u - 1e-9 * np.abs(u), p <= d + 1e-9 * np.abs(d)
    if phase_at == At.OPEN:
        code = np.select([buys & high, ~buys & low], [1, 2], 0)
    else:
        lu, ld = locked_up[instrument_idx], locked_down[instrument_idx]
        blocks = [buys & (lu == 1), buys & (lu == -1) & high,
                  ~buys & (ld == 1), ~buys & (ld == -1) & low]  # fmt: skip
        code = np.select(blocks, [1, 3, 2, 4], 0)
    out: I8 = code.astype(np.int8)
    return out


def fill_order(side: I8, purpose: I8, instrument_idx: I32) -> I64:
    """The orders' rows in the order a fill phase takes them (5.6.3 (2)): long sells, covers,
    short sales, long buys; within a group exit orders first, then by instrument: its position
    in the market block, which is the sort position of its `instrument_id` (5.6.1's state)."""
    group = np.zeros(len(side), np.int64)
    for rank, code in enumerate((Side.SELL, Side.BUY_TO_COVER, Side.SELL_SHORT, Side.BUY)):
        group[side == code] = rank
    rows: I64 = np.lexsort((instrument_idx, -purpose.astype(np.int64), group))
    return rows


#: No cost: one component of 0 bp, which every candidate reads.
NO_COST: F64 = np.zeros((1, 1))
#: No commission (0 bp, a minimum of 0), no impact (a coefficient of 0, so no ADV is read) and
#: nothing filled before in the session: one value every candidate reads.
NO_COMMISSION: F64 = np.zeros((1, 2))
NO_IMPACT: F64 = np.zeros(1)
NO_ADV: F64 = np.full(1, np.nan)
NONE_BEFORE: I64 = np.zeros(1, np.int64)


def _ahead(qty: I64, instrument_idx: I32) -> I64:
    """Per candidate, the quantity of the candidates of its instrument before it in the given
    order: what one allocation step has already put on that instrument and side, which its
    `Q_before` adds to the session's (5.6.7, accumulating)."""
    before: I64 = np.zeros(len(qty), np.int64)
    for i in np.unique(instrument_idx).tolist():
        rows = np.flatnonzero(instrument_idx == i)
        before[rows] = np.cumsum(qty[rows]) - qty[rows]
    return before


def need(qty: I64, price: F64, minor_unit: int, cost_bps: F64 = NO_COST, *,
         commission: F64 = NO_COMMISSION, impact: F64 = NO_IMPACT, adv: F64 = NO_ADV,
         a2: float = 0.5, q_before: I64 = NONE_BEFORE) -> I64:  # fmt: skip
    """`need_i(q) = round_minor(q x O_i) + sum_c round_minor(cost_ic(q))` in minor units, each
    an entry rounded once as the fill books it (5.6.7, 5.6.1); `cost_bps` holds a row per
    candidate (or one row for all) and a column per component of 5.6.8 proportional to the
    amount, in bp. One share at 1.005 with a minor unit of 0.01 needs 101, not 100.

    The components that are not proportional, each 0 where nothing fills and with κ already
    in its values: `commission`, a row per candidate of (bp, minimum in the currency's unit),
    `max(minimum, N x bp / 1e4)`; `impact`, per candidate `κ P Y sigma^a3` in the currency's unit,
    times `Q_after (Q_after / ADV)^a2 - Q_before (Q_before / ADV)^a2` with `adv` and `a2`, and
    `q_before` the quantity the session has already filled of that instrument and side (5.6.8,
    #311). Each takes a row per candidate or one for all; the defaults charge nothing."""
    n = len(qty)
    read: F64 = np.where(qty > 0, price, 0.0)
    amount: F64 = qty * read * 10.0**minor_unit
    costs: I64 = _state.round_minor(amount[:, None] * cost_bps / 1e4).sum(axis=1)
    charged = np.maximum(commission[:, 1] * 10.0**minor_unit, amount * commission[:, 0] / 1e4)
    costs = costs + _state.round_minor(np.where(qty > 0, charged, 0.0))
    coefficient = np.broadcast_to(impact, n)
    moving = (qty > 0) & (coefficient != 0)
    if moving.any():
        days = np.broadcast_to(adv, n)
        if not (days[moving] > 0).all():  # NaN is not above 0
            raise AssertionError("an impact without a positive ADV to read it against")
        safe = np.where(moving, days, 1.0)
        start = np.broadcast_to(q_before, n).astype(np.float64)
        after = start + qty
        moved = after * (after / safe) ** a2 - start * (start / safe) ** a2
        paid = np.where(moving, coefficient * moved, 0.0) * 10.0**minor_unit
        costs = costs + _state.round_minor(paid)
    return _state.round_minor(amount) + costs


def allocate(fillable_qty: I64, price: F64, lot: I64, instrument_idx: I32, cash_minor: int,
             minor_unit: int, cost_bps: F64 = NO_COST, *, commission: F64 = NO_COMMISSION,
             impact: F64 = NO_IMPACT, adv: F64 = NO_ADV, a2: float = 0.5,
             q_before: I64 = NONE_BEFORE) -> I64:  # fmt: skip
    """5.6.7's buy cash allocation, per buy candidate (its fillable quantity `f_i`, its fill
    price and its lot): (1) `k = min(1, cash / sum need_i(f_i))` and `q_i = floor_lot(k x f_i)`;
    (2) while `sum need_i(q_i)` is above the cash, the candidate with the highest fill ratio
    `q_i / f_i`, the lowest instrument on a tie, gives up one lot. The cash left is not spent
    on another share. The costs are `need`'s; a candidate's `Q_before` is the session's
    (`q_before`) and the quantities of the candidates of its instrument before it (`_ahead`),
    so splitting an order does not lower the total. It ends: each turn takes a lot away, and
    no share needs no cash; cash below 0 buys nothing."""
    cash = max(cash_minor, 0)
    session = np.broadcast_to(q_before, len(fillable_qty))

    def total(qty: I64) -> int:
        start = session + _ahead(qty, instrument_idx)
        return int(need(qty, price, minor_unit, cost_bps, commission=commission, impact=impact,
                        adv=adv, a2=a2, q_before=start).sum())  # fmt: skip

    whole = total(fillable_qty)
    k = min(1.0, cash / whole) if whole else 1.0
    scaled: F64 = k * fillable_qty.astype(np.float64)
    qty = _shares.floor_lot(scaled, lot)
    while total(qty) > cash:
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


#: `volume_cap`'s reasons: what held an order back, by 5.6.6's names.
CAP_REASONS = {1: "adv", 2: "bar_volume", 3: "capacity_unknown", 4: "open_auction_volume"}
#: `volume_cap`'s `cap_mode` codes, `[execution] volume_cap`'s values (5.6.6).
SESSION_CAP, PRIOR_CAP = 0, 1


def volume_cap(qty: I64, side: I8, instrument_idx: I32, order: I64, adv: F64,
               adv_sessions: I64, volume: F64, lot: I64, eta: float, psi: float,
               min_obs: int, auction: F64, psi_open: float,
               cap_mode: int = SESSION_CAP) -> tuple[I64, I8]:  # fmt: skip
    """5.6.6, per order: how much of `qty` the session's volume cap lets fill, and what held
    the rest back. Per instrument, `floor_lot(min(eta x ADV, psi x volume))`, shared by the
    orders of one physical direction (buys and covers; sells and short sales), which take it
    in `order` (5.6.3). The reason is 0 where the cap left the order whole, else 1 `adv` or 2
    `bar_volume`, the smaller term (`adv` where they are equal); 3 `capacity_unknown` where
    fewer than `min_obs` sessions hold the ADV or the second term has no volume: none fills.
    `auction`: the opening auction's volume of an open-phase fill, NaN where none is given;
    where it is, the second term is `psi_open x auction`, reason 4 `open_auction_volume`,
    and the session's volume is not read (decided 2026-12-10, #1154).
    `cap_mode` `PRIOR_CAP`, `volume_cap = "prior"`: `floor_lot(eta x ADV)` alone, data before
    the session, so neither volume, given or not, is read."""
    prior = cap_mode == PRIOR_CAP
    adv_term = eta * adv
    by_auction = np.isfinite(auction)
    second = np.where(by_auction, psi_open * np.where(by_auction, auction, 0.0), psi * volume)
    bar_term = np.full(len(adv), np.inf) if prior else second
    known = (adv_sessions >= max(min_obs, 1)) & np.isfinite(adv_term)
    known &= np.isfinite(bar_term) | prior
    smaller = np.where(known, np.minimum(adv_term, bar_term), 0.0)
    cap = _shares.floor_lot(np.maximum(smaller, 0.0), lot)
    term = np.where(adv_term <= bar_term, 1, np.where(by_auction, 4, 2))
    buying = (side == Side.BUY) | (side == Side.BUY_TO_COVER)
    used = np.zeros((len(adv), 2), np.int64)
    take, reason = np.zeros(len(qty), np.int64), np.zeros(len(qty), np.int8)
    for row in (int(r) for r in order):
        i, d = int(instrument_idx[row]), 0 if buying[row] else 1
        if qty[row] <= 0:
            continue
        if not known[i]:
            reason[row] = 3
            continue
        take[row] = min(int(qty[row]), max(int(cap[i]) - int(used[i, d]), 0))
        used[i, d] += take[row]
        reason[row] = term[i] if take[row] < qty[row] else 0
    return take, reason


def bar_cap(qty: I64, instrument_idx: I32, order: I64, volume: F64,
            fraction: float) -> tuple[I64, I8]:  # fmt: skip
    """5.6.15's volume cap of the `zipline` preset, per order: `int(fraction x volume)` shares
    of the instrument's bar, zipline 3.2.1's `FixedBasisPointsSlippage` figure, shared by every
    order on the instrument, buys and sales alike, which take it in `order`, the order they
    were placed. The reason is 0 where the cap left the order whole, else 2 `bar_volume`; 3
    `capacity_unknown` where the bar has no volume to take a share of: none fills."""
    known = np.isfinite(volume)
    cap = np.where(known, fraction * np.where(known, volume, 0.0), 0.0).astype(np.int64)
    used = np.zeros(len(volume), np.int64)
    take, reason = np.zeros(len(qty), np.int64), np.zeros(len(qty), np.int8)
    for row in (int(r) for r in order):
        i = int(instrument_idx[row])
        if qty[row] <= 0:
            continue
        if not known[i]:
            reason[row] = 3
            continue
        take[row] = min(int(qty[row]), max(int(cap[i]) - int(used[i]), 0))
        used[i] += take[row]
        reason[row] = 2 if take[row] < qty[row] else 0
    return take, reason
