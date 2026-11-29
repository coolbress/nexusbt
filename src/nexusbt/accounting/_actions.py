"""A share event on a holding (spec 5.6.10): splits, reverse splits, stock dividends, bonus
issues and capital reductions, by the exact ratio of `_ratios`.

Which events take effect in a session, and the session a pay date falls in, are the caller's
(5.3.3a, 5.6.3 (1)(a)); the pending orders of the instrument are rebased beside this.
"""

from __future__ import annotations

import dataclasses
import math
from fractions import Fraction

import numpy as np

from nexusbt.accounting import _ratios, _state
from nexusbt.accounting._state import AccountState


@dataclasses.dataclass(frozen=True, slots=True)
class ShareChange:
    """What one share event did to one holding: the holding after, the fraction of a new share
    it left, that fraction's cash entry (`cash_in_lieu`) rounded and before rounding, both in
    minor units, and the new shares locked for sale. The events' file schema is T3.14a's."""

    instrument_idx: int
    ratio: Fraction
    qty: int
    fraction: Fraction
    cash_in_lieu_minor: int
    cash_in_lieu_unrounded: float
    locked_qty: int


def convert_holding(
    state: AccountState,
    instrument_idx: int,
    ratio: Fraction,
    prev_close: float,
    minor_unit: int,
    *,
    session: int,
    locked_until_session: int = -1,
) -> tuple[AccountState, ShareChange]:
    """The holding of one instrument at the start of `session`, by `ratio`: `q'` in whole
    shares, the fraction paid in cash at `prev_close`, the previous raw close, in new-share
    terms and rounded once (a short pays it), and `avg_cost` and the high-water close divided
    by the ratio. The shares a long holding gains are not sellable before the start of
    `locked_until_session`, a stock dividend's or bonus issue's pay date under
    `bonus_shares_tradable = at_pay_date`; -1, or a session already here, locks none."""
    i, held = instrument_idx, int(state.qty[instrument_idx])
    if held > 0 and state.sellable_qty[i] != held:
        raise NotImplementedError("a share event on a holding with shares still locked")
    qty, fraction = _ratios.convert(held, ratio)
    unrounded = 0.0
    if fraction:
        if not (math.isfinite(prev_close) and prev_close > 0):
            raise NotImplementedError("a fraction's cash without a previous raw close")
        unrounded = _ratios.cash_in_lieu(held, fraction, ratio, prev_close, minor_unit)
    paid = int(_state.round_minor(np.array([unrounded]))[0])
    cash, shortfall = _state.book(state.cash_minor, paid)
    if shortfall:  # 5.6.7's list of mandatory obligations does not name it
        raise NotImplementedError("a short's fraction paid beyond the cash")
    locked = qty - held if qty > held > 0 and locked_until_session > session else 0
    columns = {name: getattr(state, name).copy() for name in (
        "qty", "sellable_qty", "locked_until_session", "avg_cost", "high_water_close",
        "opened_session")}  # fmt: skip
    columns["qty"][i] = qty
    columns["sellable_qty"][i] = max(qty - locked, 0)  # a long holding's
    if locked:
        columns["locked_until_session"][i] = locked_until_session
    for name in ("avg_cost", "high_water_close"):
        if math.isfinite(price := float(columns[name][i])):  # the float64 nearest `price / ratio`
            columns[name][i] = float(Fraction(price) / ratio)
    if qty == 0:  # nothing is held: the cells of an instrument that never was
        columns["avg_cost"][i] = columns["high_water_close"][i] = np.nan
        columns["opened_session"][i] = -1
    state = dataclasses.replace(state, cash_minor=cash, **columns)
    return state, ShareChange(i, ratio, qty, fraction, paid, unrounded, locked)


def unlock(state: AccountState, session: int) -> AccountState:
    """At `session_start` of `session`: the new shares whose `locked_until_session` has come
    enter `sellable_qty` (5.6.10, 5.6.3 (1)), so an order of that session's open can sell
    them."""
    due = (state.locked_until_session >= 0) & (state.locked_until_session <= session)
    if not due.any():
        return state
    sellable = np.where(due, np.maximum(state.qty, 0), state.sellable_qty)
    until = np.where(due, -1, state.locked_until_session).astype(np.int32)
    return dataclasses.replace(state, sellable_qty=sellable, locked_until_session=until)
