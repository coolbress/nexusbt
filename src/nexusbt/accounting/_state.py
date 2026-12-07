"""The columnar account state of one sleeve and its booking functions (spec 5.6.1).

2.4's seam: the functions here exchange only arrays, integer and float scalars and integer
codes, so that another implementation with the same signatures can take their place. The order
table (5.6.2) joins the state with T3.4, and the ledger's manual instructions with 5.9.6.
"""

from __future__ import annotations

import dataclasses  # the module: a function imported by name would be one of the seam's
from typing import Any

import numpy as np
import numpy.typing as npt
import pyarrow as pa

I8 = npt.NDArray[np.int8]
I32 = npt.NDArray[np.int32]
I64 = npt.NDArray[np.int64]
F64 = npt.NDArray[np.float64]
Flags = npt.NDArray[np.bool_]
#: 5.6.1: how far below a half, in minor units, an amount still rounds up (#910 Decisions).
HALF_TOLERANCE = 1e-6


@dataclasses.dataclass(frozen=True, slots=True)
class AccountState:
    """5.6.1's arrays. Holdings have one cell per instrument of the market block, at the sort
    position of its `instrument_id`; receivables and entitlements have one cell per row. Times
    are UTC microseconds, sessions are positions in the market's calendar, money is in minor
    units of the sleeve's currency."""

    cash_minor: int
    qty: I64  # signed: a short is negative
    sellable_qty: I64
    locked_until_session: I32
    avg_cost: F64  # a raw price, not an entry
    high_water_close: F64  # for a short, the lowest close since entry
    opened_session: I32
    receivable_kind: I8
    receivable_instrument_idx: I32
    receivable_amount_minor: I64  # a payable is negative
    receivable_pay_session: I32
    receivable_estimated: Flags
    receivable_ts_known: I64
    entitlement_event_chain_id: pa.Array
    entitlement_instrument_idx: I32
    entitlement_qty: I64
    entitlement_ts_terms_expected: I64
    entitlement_amount_minor: I64  # the after-the-fact amount: for reports, never a decision input
    seq: int = 0
    state_version: int = 0
    ruined: bool = False
    ruined_session: int = -1
    reserved_minor: int = 0  # short collateral (5.6.7)
    # The order table (5.6.2), one cell per order; its codes and its state machine are
    # `nexusbt.execution`'s. The two string tables are the side dictionaries of the ids.
    _: dataclasses.KW_ONLY
    order_seq: I64
    order_instrument_idx: I32
    order_purpose: I8
    order_side: I8
    order_type: I8
    order_at: I8
    order_tif: I8
    order_limit_price: F64
    order_stop_price: F64
    order_max_age_sessions: I32  # -1: none
    order_requested_qty: I64
    order_filled_qty: I64
    order_cancelled_qty: I64
    order_remaining_qty: I64
    order_trigger_state: I8
    order_status: I8
    order_oco_group: I64
    order_eligible_from_session: I32
    order_age_sessions: I32
    order_decision_price: F64
    order_decision_id_idx: I32
    order_id: pa.Array
    decision_id: pa.Array
    # The rows a session's start books (`_journal`), one cell per row, and of each receivable
    # the position of the row that booked it, whose chain its payment's row takes.
    receivable_journal_row: I64
    journal_kind: I8
    journal_session: I32
    journal_instrument_idx: I32
    journal_amount_minor: I64
    journal_amount_unrounded: F64
    journal_qty_delta: I64
    journal_ts_known: I64
    # out of `repr`, which an Arrow array writes with its address: two equal runs compare
    journal_event_chain_id: pa.Array = dataclasses.field(repr=False)
    # Each cash distribution booked on a holding (5.6.11), one cell per chain, kept after it
    # is paid so that a later version is corrected against it (5.3.3a (7), `_corrections`):
    # the holding it is on, the money booked so far, whether it is paid, and the version's
    # ex-date (UTC microseconds), pay date (days since 1970, -1 none) and its status's code;
    # `paid_moved`, how many times a later version changed the settlement after payment (#1083
    # Decision 1 (c), a dividend data warning); `ex_session`, the calendar position of the
    # ex-date's session (-1 not known); `paid_estimated`, paid on a date marked `estimated`
    # (6.6 E28).
    booked_instrument_idx: I32
    booked_qty: I64
    booked_amount_minor: I64
    booked_paid: I8
    booked_ts_effective: I64
    booked_pay_date: I32
    booked_pay_status: I8
    booked_paid_moved: I32
    booked_ex_session: I32
    booked_paid_estimated: I8
    booked_event_chain_id: pa.Array = dataclasses.field(repr=False)

    @classmethod
    def start(cls, n_instruments: int, cash_minor: int) -> AccountState:
        """A sleeve funded with `cash_minor` that holds nothing and is owed nothing."""

        def cells(dtype: npt.DTypeLike, n: int = 0, fill: float = 0) -> Any:
            return np.full(n, fill, dtype)

        n = n_instruments
        kinds = {"I8": np.int8, "I32": np.int32, "I64": np.int64, "F64": np.float64}
        orders = {f.name: cells(kinds[f.type]) if f.type in kinds else pa.array([], pa.string())
                  for f in dataclasses.fields(cls) if f.kw_only}  # fmt: skip
        return cls(
            cash_minor, cells(np.int64, n), cells(np.int64, n), cells(np.int32, n, -1),
            cells(np.float64, n, np.nan), cells(np.float64, n, np.nan), cells(np.int32, n, -1),
            cells(np.int8), cells(np.int32), cells(np.int64), cells(np.int32), cells(np.bool_),
            cells(np.int64), pa.array([], pa.string()), cells(np.int32), cells(np.int64),
            cells(np.int64), cells(np.int64), **orders,
        )  # fmt: skip


def round_minor(unrounded: F64) -> I64:
    """An entry's amount, in minor units before rounding, rounded once and half up: a half goes
    away from zero, and a value 1e-6 or less short of a half is the half (a float64 product such
    as 1.005 x 100 = 100.49999999999999 is 101). The mode every entry of M1b takes; a pack's
    `[rounding]` comes with T3.23."""
    size = np.abs(unrounded)
    whole = np.floor(size)
    up = size - whole >= 0.5 - HALF_TOLERANCE
    rounded: I64 = (np.sign(unrounded) * (whole + up)).astype(np.int64)
    return rounded


def book(cash_minor: int, amount_minor: int) -> tuple[int, int]:
    """Cash after one entry, and the entry's `shortfall` (1 or 0): a debit that leaves cash
    below zero. A mandatory obligation is booked as it is even then (5.6.7); that a fill never
    is such a debit is the sizing's work."""
    after = cash_minor + amount_minor
    return after, int(amount_minor < 0 and after < 0)


def position_values(qty: I64, mark: F64, minor_unit: int) -> I64:
    """Each holding at its valuation price, in minor units: signed quantity x raw price. An
    instrument that is not held is worth 0 whatever its price cell holds, as is a holding
    with no price, a spun-off one before its first bar (5.6.12)."""
    held = (qty != 0) & (mark > 0)  # NaN is not above 0
    value = np.zeros(len(qty), np.int64)
    value[held] = round_minor(qty[held] * mark[held] * 10.0**minor_unit)
    return value


def last_known(instrument_idx: I32, ts_available: I64, asof: int, n_instruments: int) -> I64:
    """For each instrument, the last row (rows are oldest first) whose `ts_available <= asof`,
    or -1: INV-01 for the valuation prices."""
    row = np.full(n_instruments, -1, np.int64)
    usable = np.flatnonzero(ts_available <= asof)
    row[instrument_idx[usable]] = usable  # a later row of the same instrument overwrites
    return row
