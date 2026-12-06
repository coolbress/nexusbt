"""Columnar account state, integer minor-unit booking, corporate actions, valuation, NAV bridge."""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

from nexusbt.accounting import _state
from nexusbt.accounting._state import AccountState as AccountState

if TYPE_CHECKING:
    from nexusbt.contracts import ActionsAt, ResolvedActions, SessionInputs

_EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)


@dataclass(frozen=True, slots=True)
class AccountingPolicy: ...


@dataclass(frozen=True, slots=True)
class Event:
    """What a session booked, for its bridge row: `kind` is the line, `distributions`, `taxes`
    or `action_corrections`, with its signed amount in minor units, or `fill` or `terminal` (a
    delisting's), whose rows are not built."""

    kind: str = ""
    amount_minor: int = 0


@dataclass(frozen=True, slots=True)
class Marks:
    """The raw closes a valuation may read (NaN, or 0 or below: no close), one row per bar,
    oldest first: the instrument's position in the market block, the price, and the instant the
    bar became available (UTC microseconds). `minor_unit` is the market pack's: 0 for KRW, 2
    for USD. For the stale valuation price (5.6.3 (6)): each row's session start, the resolver
    at the start of the valued session and the block's `instrument_id`s by position; without
    `actions`, no corporate action is read, and an earlier close is taken as it is."""

    instrument_idx: _state.I32
    price: _state.F64
    ts_available: _state.I64
    minor_unit: int
    session_open: _state.I64 | None = None
    actions: ActionsAt | None = None
    instruments: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class FxView: ...


@dataclass(frozen=True, slots=True)
class Valuation:
    """One sleeve at one instant, in minor units of its currency (5.6.9). `receivables_minor`
    holds the receivables and payables whose amount was known by then; `unknown_minor` what the
    reports add after the fact: the amounts of the entitlements of unknown amount and of the
    receivables not yet known. A short's rule estimate, which the after-the-fact amount
    replaces, comes with shorting."""

    cash_minor: int
    position_minor: _state.I64
    receivables_minor: int
    unknown_minor: int

    @property
    def decision_value(self) -> int:
        """What sizing, orders and the account rules read; a session's `nav_decision`."""
        return self.cash_minor + int(self.position_minor.sum()) + self.receivables_minor

    @property
    def nav_economic(self) -> int:
        """The report series: no rule reads it."""
        return self.decision_value + self.unknown_minor


@dataclass(frozen=True, slots=True)
class BridgeRows:
    """5.6.9's bridge columns of one sleeve and day, in minor units; `fx` is of the
    base-currency aggregation."""

    price_pnl: int = 0
    distributions: int = 0
    action_corrections: int = 0
    costs: int = 0
    financing: int = 0
    taxes: int = 0  # #921 Decisions, 6
    external_flows: int = 0
    fx: int = 0
    rounding: int = 0

    @property
    def total(self) -> int:
        """The sum INV-06 holds equal to the day's change of `nav_economic`."""
        return (self.price_pnl + self.distributions + self.action_corrections + self.costs
                + self.financing + self.taxes + self.external_flows + self.fx
                + self.rounding)  # fmt: skip


#: 5.9.1's table: the line of the bridge each kind of `account_events` feeds; a kind not here
#: feeds none. A `price_pnl` kind is a fill's cash, which that line adds to the change of the
#: positions' values.
LINE = {
    **dict.fromkeys(("fill_cash", "user_fill", "user_trade", "user_correct"), "price_pnl"),
    "cost": "costs",
    **dict.fromkeys(("dividend_entitlement", "dividend_short", "cash_in_lieu",
                     "terminal_entitlement", "approximated"), "distributions"),
    "action_correction": "action_corrections",
    **dict.fromkeys(("borrow_fee", "short_rebate", "cash_interest", "margin_interest"),
                    "financing"),
    **dict.fromkeys(("dividend_tax", "tax_payment"), "taxes"),
    "external_flow": "external_flows",
    "fx_conversion": "fx",
}  # fmt: skip
_ROWED = ("distributions", "action_corrections", "costs", "financing", "taxes",
          "external_flows", "fx")  # fmt: skip


def bridge_of(positions_change: int, rows: Sequence[tuple[str, int, float]]) -> BridgeRows:
    """A day's bridge row of one sleeve and currency, each line from its own inputs (5.6.9,
    #921 Decisions, 3): `price_pnl` the change of the positions' values plus the day's fills'
    cash; each of the seven lines `distributions` to `fx` the sum of its rows'
    `amount_unrounded`, rounded once half up; `rounding` those rows' `amount_minor` less the
    seven. `rows` are the day's `account_events` as (kind, `amount_minor`,
    `amount_unrounded`). Two dividends of half a cent, each booked as 1 cent, are
    `distributions` 1 and `rounding` 1."""
    price, booked = positions_change, 0
    unrounded = dict.fromkeys(_ROWED, 0.0)
    for kind, amount, raw in rows:
        line = LINE.get(kind)
        if line == "price_pnl":
            price += amount
        elif line is not None:
            unrounded[line] += raw
            booked += amount
    lines = {k: int(_state.round_minor(np.array([v]))[0]) for k, v in unrounded.items()}
    return BridgeRows(price_pnl=price, rounding=booked - sum(lines.values()), **lines)


def apply_session_start(
    state: AccountState,
    session: SessionInputs,
    actions: ResolvedActions,
    policy: AccountingPolicy,
) -> tuple[AccountState, list[Event]]:
    raise NotImplementedError


def value(state: AccountState, marks: Marks, fx: FxView, *, asof: dt.datetime) -> Valuation:
    """The sleeve as known at `asof` (INV-01): each holding at its last close available by
    then, with `marks.actions` at the stale valuation price where that close is an earlier
    session's, and the receivables whose amount was known by then. The caller gives the
    resolver of the session valued: one started after `asof` stops, an older one is not told
    apart. `fx` is read only where sleeves are combined in the base currency, which is not
    here."""
    from nexusbt.accounting import _marks

    cutoff = (asof - _EPOCH) // dt.timedelta(microseconds=1)
    # Oldest first whatever order the rows came in; a session without a close, or with one that
    # is not a number above 0, leaves the last valid one (5.6.3, 4.4).
    rows = np.argsort(marks.ts_available, kind="stable")
    rows = rows[np.isfinite(marks.price[rows]) & (marks.price[rows] > 0)]
    row = _state.last_known(
        marks.instrument_idx[rows], marks.ts_available[rows], cutoff, len(state.qty)
    )
    if ((state.qty != 0) & (row < 0)).any():
        raise RuntimeError(f"a held instrument has no close available at {asof.isoformat()}")
    price = np.append(marks.price[rows], np.nan)[row]  # row -1, not held: a cell not read
    if marks.actions is not None:
        if marks.session_open is None or _marks.micros(marks.actions.ts_open) > cutoff:
            raise AssertionError("a stale price needs each close's session start, and the"
                                 " resolver of a session started by `asof`")  # fmt: skip
        since = np.append(marks.session_open[rows], 0)[row]
        today = since >= _marks.micros(marks.actions.ts_open)  # a close of the session valued
        price, _ = _marks.valuation_prices(
            np.where(today, price, np.nan), np.where(today, np.nan, price), since,
            marks.actions, marks.instruments, state.qty != 0)  # fmt: skip
    known = state.receivable_ts_known <= cutoff
    owed = state.receivable_amount_minor
    return Valuation(
        state.cash_minor,
        _state.position_values(state.qty, price, marks.minor_unit),
        int(owed[known].sum()),
        int(owed[~known].sum()) + int(state.entitlement_amount_minor.sum()),
    )


def bridge(prev: Valuation, cur: Valuation, events: Sequence[Event]) -> BridgeRows:
    """The day's bridge row of one sleeve (5.6.9, INV-06), from the valuation before to this
    one: `price_pnl`, the change in the holdings' values, and `distributions`, `taxes` and
    `action_corrections`, the events' amounts. None is what the others leave of the change of
    `nav_economic`. The loop's amounts are the money its steps up to (b) book, by line, so
    `total` against that change catches money moved outside them, not a wrong amount within
    them (P-BRIDGE holds `distributions` to the events' terms). A saved run's rows are
    `bridge_of`'s, read from its `account_events`."""
    booked = {"distributions": 0, "taxes": 0, "action_corrections": 0}
    if other := sorted({e.kind for e in events if e.kind not in booked}):
        raise NotImplementedError(f"the bridge rows of events: {', '.join(other)}")
    for e in events:
        booked[e.kind] += e.amount_minor
    return BridgeRows(price_pnl=int((cur.position_minor - prev.position_minor).sum()), **booked)
