"""A delisting at a session's start (spec 5.6.13, 5.6.3 (1)(d)): a held name's observed exit,
its holding removed for the terminal value, and the E18 of the thin run for what T3.11 builds,
a held exit that was not observed and a held cash merger (5.6.12)."""

from __future__ import annotations

import bisect
import dataclasses
import datetime as dt
import math
from collections.abc import Mapping
from fractions import Fraction
from typing import Any

import numpy as np

from nexusbt.accounting import _actions, _ratios, _state
from nexusbt.accounting._state import AccountState
from nexusbt.contracts import (
    ID_COLUMN,
    CapabilityError,
    DecimalRatioPolicy,
    HeldPath,
    SessionInputs,
    TerminalRule,
    terminal_value,
)

#: The receivables table's `kind` of a delisting's terminal amount (4.6's codes end at 4).
TERMINAL_CASH = 5
_EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)


def _exits(inputs: SessionInputs) -> list[tuple[int, int, Mapping[str, Any]]]:
    """Each delisting row of an instrument of the market block, with that instrument's position
    and the position of its terminal session x, the first on or after `exit_date` (5.6.13)."""
    if not inputs.delistings:
        return []
    if not inputs.calendar:
        raise AssertionError("a delisting row without the market's calendar")
    return [(inputs.instruments.index(row[ID_COLUMN]),
             bisect.bisect_left(inputs.calendar, row["exit_date"]), row)
            for row in inputs.delistings if row[ID_COLUMN] in inputs.instruments]  # fmt: skip


def leaving(inputs: SessionInputs) -> list[tuple[int, Mapping[str, Any]]]:
    """The instruments, by position, and rows whose terminal session is this one."""
    return [(i, row) for i, x, row in _exits(inputs) if x == inputs.session]


def stop_left(state: AccountState, inputs: SessionInputs) -> None:
    """Stops where a name whose terminal session has passed is held, or has an order with
    quantity to fill: bought or ordered since, or made by a share event applied late."""
    for i, x, _ in _exits(inputs):
        live = state.order_remaining_qty[state.order_instrument_idx == i].any()
        if x < inputs.session and (state.qty[i] or live):
            raise NotImplementedError("a holding or a live order of a name after its terminal"
                                      " session: 5.6.2's no_instrument")  # fmt: skip


def not_built(inputs: SessionInputs, table: str, event: str, instrument_id: str, what: str,
              why: str, clause: str) -> CapabilityError:  # fmt: skip
    """M1b's E18 for what T3.11 builds on a held name, `event` a row or a chain of `table`."""
    day = str(inputs.calendar[inputs.session]) if inputs.calendar else f"{inputs.session}"
    return CapabilityError(
        what=f"{what} is not built yet",
        where=f"{table}, on {event} of {instrument_id}, read at the session of {day}",
        why=why,
        fix=f"end the run before {day}",
        more=f"spec {clause} and 6.6 E18; ticket T3.11",
        layer=f"config — {table} {event}",
    )


def _unit_factor(inputs: SessionInputs, i: int, row: Mapping[str, Any],
                 policy: DecimalRatioPolicy) -> float:  # fmt: skip
    """`ref_units / ref_price` (5.6.13): 1 over the exact ratios of the share events that took
    effect after the session of `ref_date` and before x, this one. For a name with a share
    event or a cash distribution, reading which those are takes that session's start. It
    stops on what the units or this ticket do not cover, and on a share event still waiting
    for its terms, however long ago it took effect."""
    now, before = inputs.actions, inputs.before
    if now is None or before is None:
        raise AssertionError("a held delisting without the resolver at the session's start")
    mine = [(r, r.ts_effective) for r in now.actions.chains.values()
            if r.instrument_id == inputs.instruments[i] and r.effective
            and r.ts_effective is not None and r.ts_effective <= now.ts_open
            and (r.kind in _ratios.SPLIT_TYPE or r.kind in _actions.CASH_KINDS)]  # fmt: skip
    if any(r.kind in _ratios.SPLIT_TYPE and r.terms_pending for r, _ in mine):
        raise NotImplementedError("a held delisting with a share event waiting for its terms")
    if not mine:
        return 1.0
    ref_date = row["ref_date"]
    paid = any(r.kind in _actions.CASH_KINDS for r, _ in mine)
    if paid and ref_date > row["last_trading_date"]:  # 5.6.13 (a) subtracts those after it
        raise NotImplementedError("a cash distribution of a delisting whose ref_date is after"
                                  " its last_trading_date")  # fmt: skip
    starts = {n: ts for n, ts, _ in inputs.held_at_starts}
    starts |= {inputs.session - 1: before.ts_open, inputs.session: now.ts_open}
    since = starts.get(bisect.bisect_right(inputs.calendar, ref_date) - 1)
    if since is None:
        raise NotImplementedError("a held delisting without the start of its reference"
                                  " session: which events took effect since")  # fmt: skip
    ratio = Fraction(1)
    for r, effective in mine:
        if effective <= since:  # `ref_price` is in its terms already
            continue
        if r.kind in _actions.CASH_KINDS:
            raise NotImplementedError("a cash distribution after a delisting's reference date:"
                                      " T3.22a")  # fmt: skip
        if effective > before.ts_open:  # "until before x"
            raise NotImplementedError("a share event that takes effect in a terminal session")
        exact = _actions.exact_ratio(r, policy)
        if exact is None or r.effects.cash_per_share is not None:
            raise NotImplementedError(f"a {r.kind} with cash or without an exact ratio after a"
                                      " delisting's reference date")  # fmt: skip
        ratio *= exact
    return float(1 / ratio)


def _removed(state: AccountState, i: int) -> AccountState:
    """`state` with nothing of instrument `i` held: the cells of one that never was."""
    gone: dict[str, Any] = {"qty": 0, "sellable_qty": 0, "locked_until_session": -1,
                            "avg_cost": np.nan, "high_water_close": np.nan,
                            "opened_session": -1}  # fmt: skip
    columns = {name: getattr(state, name).copy() for name in gone}
    for name, value in gone.items():
        columns[name][i] = value
    return dataclasses.replace(state, **columns)


def settle(state: AccountState, inputs: SessionInputs, i: int, row: Mapping[str, Any],
           rule: TerminalRule, decimal_ratio: DecimalRatioPolicy) -> AccountState:  # fmt: skip
    """Instrument `i` at the start of its terminal session, its orders cancelled. Held with an
    observed exit value: the holding is removed, and 5.6.13's `terminal_value` of it is a
    receivable, its pay session the later of this one and the pay date's; where that is this
    one, it is paid here, in (d), and is cash (5.6.3 (1); #916 Decisions, 5). Its amount has
    to be public by this start. A held exit that was not observed is E18, `estimated` or
    `unobserved` under every `[delisting] policy` (#916 Decisions, 1, 4)."""
    held = int(state.qty[i])
    if held == 0:
        return state
    if held < 0:
        raise NotImplementedError("a delisting of a short holding: 5.6.13's obligation")
    if row.get("handled_by_event_id") is not None:  # TDS 5.13: no terminal value then
        raise NotImplementedError("a held delisting that a corporate action handles: T3.11")
    status = row["exit_value_status"]
    if status != "observed":
        raise not_built(
            inputs, "delistings", f"delisting {row['delisting_id']}", inputs.instruments[i],
            f"a held delisting whose exit value is {status}",
            "5.6.13 values it by [delisting] policy, and going on would keep the holding at its"
            " last price", "5.6.13")  # fmt: skip
    if not (math.isfinite(row["ref_price"]) and row["ref_price"] > 0):
        raise NotImplementedError(f"a delisting whose ref_price is {row['ref_price']}")
    factor = _unit_factor(inputs, i, row, decimal_ratio)
    if inputs.actions is None:
        raise AssertionError("a held delisting without the session's start")
    opened = inputs.actions.ts_open
    amount, known, _ = terminal_value(held, HeldPath(opened, factor), row, rule, opened)
    if amount is None:
        raise NotImplementedError("a terminal amount published after the start of the terminal"
                                  " session: T3.11")  # fmt: skip
    if not (math.isfinite(amount) and amount >= 0):
        raise NotImplementedError(f"a long holding's terminal amount of {amount}")
    pay_date = row.get("pay_date")
    paid = 0 if pay_date is None else bisect.bisect_left(inputs.calendar, pay_date)
    minor = _state.round_minor(np.array([amount * 10.0**inputs.minor_unit]))
    state = _actions.add_row(_removed(state, i), "receivable", kind=TERMINAL_CASH,
                             instrument_idx=i, amount_minor=minor[0],
                             pay_session=max(paid, inputs.session), estimated=False,
                             ts_known=(known - _EPOCH) // dt.timedelta(microseconds=1))  # fmt: skip
    return _actions.pay(state, inputs.session)  # (c) has passed: nothing else is due
