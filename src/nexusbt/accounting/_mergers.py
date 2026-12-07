"""Spec 5.6.12's stock and mixed mergers: at the start of the effective session a holding of
the old instrument becomes the new instrument's whole shares by the exact ratio, the fraction
of a share left is cash, and a mixed merger's cash per share is the holding's too (#1084)."""

from __future__ import annotations

import dataclasses
import datetime as dt
import math
from fractions import Fraction

import numpy as np

from nexusbt.accounting import _actions, _journal, _marks, _ratios, _state
from nexusbt.accounting._delistings import merger_cash, not_built
from nexusbt.accounting._state import AccountState
from nexusbt.contracts import AccountingDataError, DecimalRatioPolicy, Resolution, SessionInputs

#: The merger kinds whose consideration is the new instrument's shares (4.6).
SHARE_KINDS = ("stock_merger", "mixed_merger")


def merge_for_shares(state: AccountState, inputs: SessionInputs, i: int, chain: str,
                     r: Resolution, policy: DecimalRatioPolicy,
                     late: dt.datetime | None = None) -> AccountState:  # fmt: skip
    """A holding `q` of `i` at the start of `r`'s effective session, `r` a stock or mixed
    merger: it leaves (a `share_change` row, or a mixed merger's `terminal_entitlement` row
    of its cash `q x cash_per_share`, #1084 Decisions, 14), the new instrument gains
    `sign(q) x ((|q| x num) div den)` shares, a long holding's tradable from this session
    (Decisions, 13; a `share_change` row of the same chain), with the holding's total cost,
    and the fraction left is a `cash_in_lieu` row at the new instrument's previous close, or
    where it has none the old one's by the ratio (Decisions, 15), a short paying it; for a
    merger first known late, effective at `late`, the last price before that (Decisions,
    12). A new instrument not in the market's instruments is E13 (5.6.12)."""
    effects, held = r.effects, int(state.qty[i])
    target = effects.new_instrument_id
    if target is None or target not in inputs.instruments:
        raise _no_target(inputs, i, chain, r, target)
    j = inputs.instruments.index(target)
    event = f"{r.kind} {chain}"
    ratio = _actions.exact_ratio(r, policy)
    if ratio is None:  # 5.6.1's removal of the instrument is T3.9b's
        raise not_built(inputs, "corporate_actions", event, inputs.instruments[i],
                        f"a held {r.kind} without an exact ratio, under [corporate_actions]"
                        " decimal_ratio = 'exclude_instrument',",
                        "5.6.1 removes the instrument from the universe, which the loop does"
                        " not do yet", "5.6.1", ticket="T3.9b")  # fmt: skip
    if (state.qty[j] < 0 < held) or (held < 0 < state.qty[j]):
        side = "short" if state.qty[j] < 0 else "long"
        raise not_built(inputs, "corporate_actions", event, inputs.instruments[i],
                        f"a held {r.kind} into {target}, held {side},",
                        "a long and a short holding of one name would be one", "5.6.12",
                        ticket=None)  # fmt: skip
    qty, fraction = _ratios.convert(held, ratio)
    paid = unrounded = 0.0
    if fraction:
        price, by = last_price(inputs, j, late), Fraction(1)
        if not (math.isfinite(price) and price > 0):  # it lists today: the old one's, by ratio
            price, by = last_price(inputs, i, late), ratio
        if not (math.isfinite(price) and price > 0):
            raise _no_target(inputs, i, chain, r, target, priced=False)
        unrounded = _ratios.cash_in_lieu(held, fraction, by, price, inputs.minor_unit)
        paid = float(_state.round_minor(np.array([unrounded]))[0])
    if _state.book(state.cash_minor, int(paid))[1]:  # 5.6.7's obligations do not name it
        raise not_built(inputs, "corporate_actions", event, inputs.instruments[i],
                        f"a held {r.kind} of a short holding whose fraction's cash is more than"
                        " the cash,", "5.6.7's list of mandatory obligations does not name a"
                        " fraction's cash", "5.6.7", ticket=None)  # fmt: skip
    cost = float(state.avg_cost[i]) * held
    columns = {name: getattr(state, name).copy() for name in (
        "qty", "sellable_qty", "locked_until_session", "avg_cost", "high_water_close",
        "opened_session")}  # fmt: skip
    had = int(columns["qty"][j])
    if qty:
        was = float(columns["avg_cost"][j]) * had if had else 0.0
        columns["avg_cost"][j] = (was + cost) / (had + qty)  # the total cost carried (5.6.12)
        if not had:  # the holding goes on, in the new name's terms
            columns["opened_session"][j] = columns["opened_session"][i]
            high = float(state.high_water_close[i])
            columns["high_water_close"][j] = (
                float(Fraction(high) / ratio) if math.isfinite(high) else np.nan
            )
        columns["qty"][j] = had + qty
        columns["sellable_qty"][j] = int(columns["sellable_qty"][j]) + max(qty, 0)  # Decisions, 13
    gone = {"qty": 0, "sellable_qty": 0, "locked_until_session": -1, "avg_cost": np.nan,
            "high_water_close": np.nan, "opened_session": -1}  # fmt: skip
    for name, value in gone.items():
        columns[name][i] = value
    state = dataclasses.replace(state, cash_minor=state.cash_minor + int(paid), **columns)
    now = inputs.session
    if r.kind == "mixed_merger":  # its cash carries the holding that leaves (Decisions, 14)
        state = merger_cash(state, inputs, i, chain, r, held)
    else:
        state, _ = _journal.note(state, "share_change", chain, instrument_idx=i,
                                 qty_delta=-held, session=now)  # fmt: skip
    if qty:
        state, _ = _journal.note(state, "share_change", chain, instrument_idx=j, qty_delta=qty,
                                 session=now)  # fmt: skip
    if paid:
        state, _ = _journal.note(state, "cash_in_lieu", chain, instrument_idx=j,
                                 amount_minor=int(paid), unrounded=unrounded,
                                 session=now)  # fmt: skip
    return state


def spin_off(state: AccountState, inputs: SessionInputs, i: int, chain: str, r: Resolution,
             held: int, policy: DecimalRatioPolicy) -> AccountState:  # fmt: skip
    """5.6.12's spin-off on `held` shares of `i` at its effective start: the new instrument
    gains `sign(q) x ((|q| x num) div den)` shares, a short one a short, the parent's holding
    staying as it is. The new shares carry an average cost of 0, the parent keeping its whole
    cost, and a fraction of a share is dropped with no cash, the new instrument having no
    price yet (#1084 Decisions, 17, 18); a long holding's are tradable from this session.
    One without `new_instrument_id` or `ratio_new_per_old` is an unsupported event, the
    caller's (Decisions, 19); a new instrument not in the market is E13."""
    target = r.effects.new_instrument_id
    if target is None or target not in inputs.instruments:
        raise _no_target(inputs, i, chain, r, target)
    j, ratio = inputs.instruments.index(target), _actions.exact_ratio(r, policy)
    if ratio is None:  # 5.6.1's removal of the instrument is T3.9b's
        raise not_built(inputs, "corporate_actions", f"{r.kind} {chain}", inputs.instruments[i],
                        f"a held {r.kind} without an exact ratio, under [corporate_actions]"
                        " decimal_ratio = 'exclude_instrument',",
                        "5.6.1 removes the instrument from the universe, which the loop does"
                        " not do yet", "5.6.1", ticket="T3.9b")  # fmt: skip
    had = int(state.qty[j])
    if (had < 0 < held) or (held < 0 < had):
        raise not_built(inputs, "corporate_actions", f"{r.kind} {chain}", inputs.instruments[i],
                        f"a held {r.kind} into {target}, held {'short' if had < 0 else 'long'},",
                        "a long and a short holding of one name would be one", "5.6.12",
                        ticket=None)  # fmt: skip
    qty = _ratios.convert(held, ratio)[0]
    if not qty:
        return state
    columns = {name: getattr(state, name).copy() for name in (
        "qty", "sellable_qty", "avg_cost", "opened_session")}  # fmt: skip
    was = float(columns["avg_cost"][j]) * had if had else 0.0
    columns["avg_cost"][j] = was / (had + qty)  # the new shares' cost is 0 (Decisions, 17)
    if not had:
        columns["opened_session"][j] = inputs.session
    columns["qty"][j] = had + qty
    columns["sellable_qty"][j] = int(columns["sellable_qty"][j]) + max(qty, 0)
    state = dataclasses.replace(state, **columns)
    state, _ = _journal.note(state, "share_change", chain, instrument_idx=j, qty_delta=qty,
                             session=inputs.session)  # fmt: skip
    return state


def last_price(inputs: SessionInputs, k: int, late: dt.datetime | None) -> float:
    """Instrument `k`'s previous close (5.6.10), or for an event effective at `late` the
    last price before it, as a late event's fraction is paid (#969 Decisions, 2): the
    valuation price of the session before, as the loop keeps it (`past_prices`), and before
    the run the last valid raw close the loop was given (`last_close`), its session started
    before `late` (#1084 Decisions, 16). NaN where the loop has none."""
    if late is None:
        return _actions.previous_close(inputs, k)
    at = max((n for n, ts, _ in inputs.held_at_starts if ts < late), default=None)
    found = next((float(mark[k]) for n, mark, _ in inputs.past_prices if n == at), math.nan)
    last, opened = inputs.last_close, inputs.last_close_open_us
    if not found > 0 and last is not None and opened is not None:
        found = float(last[k]) if int(opened[k]) < _marks.micros(late) else math.nan
    return found


def _no_target(inputs: SessionInputs, i: int, chain: str, r: Resolution, target: str | None,
               priced: bool = True) -> AccountingDataError:  # fmt: skip
    """E13 of a held stock merger whose new instrument is not among the market's, or, not
    `priced`, whose fraction has no previous close to be paid at (5.6.12)."""
    name, column = inputs.instruments[i], "new_instrument_id"
    if priced:
        what = (f"{r.kind} {chain} of {name}: new_instrument_id is null" if target is None else
                f"{r.kind} {chain} of {name}: new instrument {target} is not an instrument of"
                " this market")  # fmt: skip
        fix = "ask the producer for the new instrument's row in instruments, in this market"
    else:
        what = (f"{r.kind} {chain} of {name}: no previous close of {name} or {target} to pay"
                " the fraction of a share at")  # fmt: skip
        fix, column = "ask the producer for a close before the effective session", "close"
    gives = ("a held spin-off gives the new instrument's shares" if r.kind == "spinoff" else
             "a held merger's holding becomes the new instrument's shares")  # fmt: skip
    return AccountingDataError(
        what=what, where=f"table corporate_actions, key event_id={r.event_id}, column {column}",
        why=f"{gives}, which the engine does not invent (5.6.12)",
        fix=fix, more="spec 5.6.12; 6.6 E13", layer=f"data — corporate_actions / column {column}",
        subject="corporate_actions",
    )  # fmt: skip
