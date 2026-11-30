"""The valuation price of a session (spec 5.6.3 (6)): the raw close, or without one the stale
valuation price, the last valid raw close times the price factors of the events since."""

from __future__ import annotations

import datetime as dt
import math
from enum import IntEnum

import numpy as np

from nexusbt.accounting import _state
from nexusbt.contracts import ActionsAt

_EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)


class MarkStatus(IntEnum):
    """5.9.1's `mark_status`; `NONE` where there is no price."""

    NONE = -1
    TRADED = 0
    STALE = 1
    STALE_ADJUSTED = 2


def micros(at: dt.datetime) -> int:
    """`at` as UTC microseconds."""
    return (at - _EPOCH) // dt.timedelta(microseconds=1)


def valuation_prices(close: _state.F64, last_close: _state.F64, last_open_us: _state.I64,
                     actions: ActionsAt | None, instruments: tuple[str, ...],
                     needed: _state.Flags) -> tuple[_state.F64, _state.I8]:  # fmt: skip
    """Per instrument, the price and its `MarkStatus`. `close`, this session's, where it is above
    0 (one of 0 or below is no price, 4.4). Else `last_close`, the last valid raw close of an
    earlier session (NaN: none), times the price factors of the instrument's events with effect
    that took effect after that session's start, `last_open_us`, and by this one's, as the
    resolver reads them at this session's start, `actions`: the basis the holdings are on
    (INV-06). An event waiting for its terms has no price factor yet (5.3.4), and one of
    `affects = none` is in no cumulative factor (5.3.3). Any other without a factor leaves no
    price (4.6), and stops the run where the price is `needed`."""
    traded = np.isfinite(close) & (close > 0)
    stale = ~traded & np.isfinite(last_close) & (last_close > 0)
    mark = np.where(traded, close, np.where(stale, last_close, np.nan))
    status = np.full(len(close), MarkStatus.NONE, np.int8)
    status[traded], status[stale] = MarkStatus.TRADED, MarkStatus.STALE
    if actions is None or not stale.any():
        return mark, status
    opened = micros(actions.ts_open)
    if len(instruments) != len(close) or not (last_open_us[stale] < opened).all():
        raise AssertionError("a stale price needs the block's ids and an earlier last close")
    positions = {instrument_id: i for i, instrument_id in enumerate(instruments)}
    factors: dict[int, list[float]] = {}
    for chain_id, r in actions.actions.chains.items():
        i = positions.get(r.instrument_id)
        if i is None or not stale[i] or not r.effective or r.ts_effective is None:
            continue
        if not last_open_us[i] < micros(r.ts_effective) <= opened:
            continue
        if r.terms_pending or r.affects == "none":
            continue
        factor = r.effects.price_factor
        if factor is None or not (math.isfinite(factor) and factor > 0):
            if needed[i]:
                raise NotImplementedError(f"{chain_id}: a stale price across a {r.kind} whose price"
                                          f" factor is {factor}: 4.6, T3.11")  # fmt: skip
            factor = math.nan
        factors.setdefault(i, []).append(factor)
    for i, found in factors.items():
        mark[i] *= math.prod(sorted(found))  # one order, whatever the events' ids
        status[i] = MarkStatus.STALE_ADJUSTED
    status[np.isnan(mark)] = MarkStatus.NONE
    return mark, status
