"""A delisting at a session's start (spec 5.6.13, 5.6.3 (1)(d)): a held name's observed exit,
its holding removed for the terminal value, and the E18 of the thin run for what T3.11 builds,
a held exit that was not observed and a held cash merger (5.6.12)."""

from __future__ import annotations

import bisect
import dataclasses
import datetime as dt
import math
from collections.abc import Mapping
from typing import Any

import numpy as np

from nexusbt.accounting import _actions, _ratios, _state
from nexusbt.accounting._state import AccountState
from nexusbt.contracts import (
    ID_COLUMN,
    CapabilityError,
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


def _eventful(inputs: SessionInputs, i: int) -> bool:
    """A share event or a cash distribution of instrument `i` has effect by this start, its
    terms published or not, however long ago: one after `ref_date` moves the units or the
    basis of `ref_price`, and which came after it is not read yet (#916's next change)."""
    now = inputs.actions
    if now is None:
        raise AssertionError("a held delisting without the resolver at the session's start")
    return any(r.instrument_id == inputs.instruments[i] and r.effective
               and r.ts_effective is not None and r.ts_effective <= now.ts_open
               and (r.kind in _ratios.SPLIT_TYPE or r.kind in _actions.CASH_KINDS)
               for r in now.actions.chains.values())  # fmt: skip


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
           rule: TerminalRule) -> AccountState:  # fmt: skip
    """Instrument `i` at the start of its terminal session, its orders cancelled. Held with an
    observed exit value: the holding is removed, and 5.6.13's `terminal_value` of it is a
    receivable, its pay session the later of this one and the pay date's. Its amount has to
    be public by this start. A held exit that was not observed is E18, `estimated` or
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
    if _eventful(inputs, i) or inputs.actions is None:  # `ref_price` may not be in `held`'s
        raise NotImplementedError("an observed exit of a name with a share event or a cash"
                                  " distribution: what ref_date has is not read")  # fmt: skip
    opened = inputs.actions.ts_open
    amount, known, _ = terminal_value(held, HeldPath(opened), row, rule, opened)
    if amount is None:
        raise NotImplementedError("a terminal amount published after the start of the terminal"
                                  " session: T3.11")  # fmt: skip
    if not (math.isfinite(amount) and amount >= 0):
        raise NotImplementedError(f"a long holding's terminal amount of {amount}")
    pay_date = row.get("pay_date")
    paid = 0 if pay_date is None else bisect.bisect_left(inputs.calendar, pay_date)
    minor = _state.round_minor(np.array([amount * 10.0**inputs.minor_unit]))
    return _actions.add_row(_removed(state, i), "receivable", kind=TERMINAL_CASH,
                            instrument_idx=i, amount_minor=minor[0],
                            pay_session=max(paid, inputs.session), estimated=False,
                            ts_known=(known - _EPOCH) // dt.timedelta(microseconds=1))  # fmt: skip
