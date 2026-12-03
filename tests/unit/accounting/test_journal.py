"""The rows a session's start books, for `account_events.parquet` (5.9.1; #921 Decisions, 2,
9 and 10). One instrument in won; expected values are written out by hand."""

from __future__ import annotations

import datetime as dt
from dataclasses import replace
from fractions import Fraction

import numpy as np
import pytest

from nexusbt.accounting import AccountState
from nexusbt.accounting._actions import Due, book_due, convert_holding, pay
from nexusbt.accounting._checkpoint import dump, load
from nexusbt.accounting._journal import KINDS
from nexusbt.contracts import Phase

pytestmark = pytest.mark.unit

DAYS = tuple(dt.date(2024, 1, d) for d in (8, 9, 10, 11, 12))  # Monday to Friday


def holding(qty: int) -> AccountState:
    return replace(AccountState.start(1, 0), qty=np.array([qty]), sellable_qty=np.array([qty]))


def rows(state: AccountState) -> list[tuple[object, ...]]:
    chains = state.journal_event_chain_id.to_pylist()
    return [(KINDS[k], chains[n], int(state.journal_qty_delta[n]),
             int(state.journal_amount_minor[n]))
            for n, k in enumerate(state.journal_kind.tolist())]  # fmt: skip


def test_a_split_is_one_share_change_row() -> None:
    # Decision 2's example: 100 shares and a 1-for-5 split, one row of +400 and no cash
    state, _ = convert_holding(holding(100), 0, Fraction(5), 1_000.0, 0, session=1, chain="S")
    assert rows(state) == [("share_change", "S", 400, 0)]


def test_a_fraction_is_its_own_cash_row_of_the_chain() -> None:
    # Case 3: 105 shares and a 10-to-1 consolidation are 10 and half a share, paid at the
    # previous close of 1,000 in old shares, 10,000 in new: 5,000; events applied as one
    # are written under the smallest of their chains (5.9.1's `share_change`)
    due = Due("S2+S1", 0, Fraction(1, 10), late=False, ts_effective=dt.datetime(2024, 1, 8),
              chains=("S2", "S1"))  # fmt: skip
    state, _ = convert_holding(holding(105), 0, due.ratio, 1_000.0, 0, session=1,
                               chain=due.first)  # fmt: skip
    assert rows(state) == [("share_change", "S1", -95, 0), ("cash_in_lieu", "S1", 0, 5_000)]
    assert (int(state.qty[0]), state.cash_minor) == (10, 5_000)


def test_a_capital_reductions_cash_is_an_entitlement_then_paid() -> None:
    # Decision 10's example: 100 shares, 2 to 1, 300 a share back, paid Friday: Monday's
    # rows put 30,000 in `distributions` and book it, Friday's pays it, all of one chain
    due = Due("C", 0, Fraction(1, 2), late=False, ts_effective=dt.datetime(2024, 1, 8),
              kind="capital_reduction", cash_per_share=300.0, pay_date=DAYS[4])  # fmt: skip
    state = book_due(holding(100), due, 1_000.0, 0, session=0, ts_open_us=7,
                     calendar=DAYS, lock_new=False)  # fmt: skip
    assert rows(state) == [("share_change", "C", -50, 0),
                           ("dividend_entitlement", "C", 0, 30_000),
                           ("receivable_booked", "C", 0, 30_000)]  # fmt: skip
    assert pay(state, 3) is state  # Thursday: not yet
    paid = pay(state, 4)
    assert rows(paid)[3:] == [("receivable_paid", "C", 0, 30_000)]
    assert (paid.cash_minor, len(paid.receivable_amount_minor)) == (30_000, 0)


def test_the_rows_ride_in_a_checkpoint() -> None:
    # Case 6: a resumed run starts from the rows written before the cut, so it writes none of
    # them again (`test_loop.test_resume_at_phase_boundary` compares the whole states)
    state, _ = convert_holding(holding(105), 0, Fraction(1, 10), 1_000.0, 0, session=1,
                               chain="S")  # fmt: skip
    back = load(dump(state, session=DAYS[1], phase=Phase.SESSION_START, snapshot_ids=["s"])[0])
    assert rows(back) == rows(state)
    assert back.journal_amount_unrounded.tolist() == state.journal_amount_unrounded.tolist()
