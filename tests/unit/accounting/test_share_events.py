"""Spec 5.6.10: a share event on a holding (T3.9, #914). One instrument in won unless a test
says otherwise; expected values are written out by hand."""

from __future__ import annotations

from dataclasses import replace
from fractions import Fraction

import numpy as np
import pytest

from nexusbt.accounting import AccountState
from nexusbt.accounting._actions import convert_holding, unlock

pytestmark = pytest.mark.unit


def holding(qty: int, avg_cost: float = np.nan, cash_minor: int = 0) -> AccountState:
    cost = np.array([avg_cost])
    return replace(AccountState.start(1, cash_minor), qty=np.array([qty]),
                   sellable_qty=np.array([max(qty, 0)]), avg_cost=cost, high_water_close=cost,
                   opened_session=np.array([0], np.int32))  # fmt: skip


def test_average_cost_that_does_not_divide() -> None:
    # 100 shares at an average cost of 1,000 won across a 3-for-1 split: `avg_cost / ratio` is
    # the float64 nearest a third of 1,000, as 5.6.1 keeps the column, with no rounding added.
    state, change = convert_holding(holding(100, 1000.0), 0, Fraction(3, 1), 1200.0, 0, session=5)
    assert (int(state.qty[0]), int(state.sellable_qty[0]), change.fraction) == (
        300, 300, Fraction(0))  # fmt: skip
    assert state.avg_cost[0] == 1000 / 3 == 333.3333333333333
    assert state.high_water_close[0] == 1000 / 3
    assert (state.cash_minor, change.cash_in_lieu_minor, change.locked_qty) == (0, 0, 0)
    # The quotient is rounded once: 13,437.29 by 3/7 is 31,353.67666666667, where the product
    # by 7 divided by 3 in floats gives 31,353.676666666666.
    state, _ = convert_holding(holding(30, 13437.29), 0, Fraction(3, 7), 1.0, 0, session=5)
    assert state.avg_cost[0] == 31353.67666666667 != 13437.29 * 7 / 3


def test_stock_dividend_fraction_is_paid_in_cash() -> None:
    # 5.6.10's holding sentence is of the section's ratio, and 4.6 sends `stock_dividend` and
    # `bonus_issue` to "5.6.10 ratio": 7 shares and 0.10 new shares a share are 7.7, so 7
    # shares and 0.7 of one in cash at 11,000 / 1.1 = 10,000 won; no new share to lock.
    state, change = convert_holding(holding(7), 0, Fraction(110, 100), 11_000.0, 0, session=5,
                                    locked_until_session=8)  # fmt: skip
    assert (change.qty, change.fraction, change.cash_in_lieu_minor) == (7, Fraction(7, 10), 7_000)
    assert (state.cash_minor, int(state.sellable_qty[0]), change.locked_qty) == (7_000, 7, 0)
    assert state.locked_until_session[0] == -1


def test_short_holding_pays_the_fraction_and_locks_nothing() -> None:
    # 5.6.10: -7 shares 1:3 are -2 shares, and a third of a share paid at 1,000 x 3 won; a
    # stock dividend on a short grows it by the ratio, and the lock is not a short's.
    state, change = convert_holding(holding(-7, 900.0, 5_000), 0, Fraction(1, 3), 1000.0, 0,
                                    session=5)  # fmt: skip
    assert (int(state.qty[0]), state.cash_minor, state.avg_cost[0]) == (-2, 4_000, 2700.0)
    assert (change.cash_in_lieu_minor, int(state.sellable_qty[0])) == (-1_000, 0)
    state, change = convert_holding(holding(-100), 0, Fraction(110, 100), 1000.0, 0, session=5,
                                    locked_until_session=8)  # fmt: skip
    assert (int(state.qty[0]), change.locked_qty, int(state.sellable_qty[0])) == (-110, 0, 0)
    # 5.6.7 does not list the fraction among the obligations booked beyond the cash.
    with pytest.raises(NotImplementedError, match="paid beyond the cash"):
        convert_holding(holding(-7, 900.0, 500), 0, Fraction(1, 3), 1000.0, 0, session=5)


def test_holding_converted_to_nothing_leaves_empty_cells() -> None:
    # G-122 (b): 90 shares 1:100 at a previous close of 0.40 dollars are 0 shares and 36.00.
    state, change = convert_holding(holding(90, 0.5), 0, Fraction(1, 100), 0.40, 2, session=5)
    assert (int(state.qty[0]), change.fraction, state.cash_minor) == (0, Fraction(9, 10), 3_600)
    assert np.isnan([state.avg_cost[0], state.high_water_close[0]]).all()
    assert (int(state.sellable_qty[0]), int(state.opened_session[0])) == (0, -1)


def test_new_shares_are_locked_until_their_session() -> None:
    # 100 shares and 10 new ones, locked until session 8: not sellable in 5 to 7, sellable
    # from the start of 8. Without a pay date, or with one already here, nothing is locked.
    state, change = convert_holding(holding(100), 0, Fraction(110, 100), 11_000.0, 0, session=5,
                                    locked_until_session=8)  # fmt: skip
    assert (change.locked_qty, int(state.qty[0]), int(state.sellable_qty[0])) == (10, 110, 100)
    assert int(unlock(state, 7).sellable_qty[0]) == 100
    opened = unlock(state, 8)
    assert (int(opened.sellable_qty[0]), int(opened.locked_until_session[0])) == (110, -1)
    # Each instrument by its own session, and a locked holding partly sold: 40 held, 30 sellable.
    three = replace(AccountState.start(3, 0), qty=np.array([40, 220, 50]),
                    sellable_qty=np.array([30, 200, 50]),
                    locked_until_session=np.array([4, 6, -1], np.int32))  # fmt: skip
    due = unlock(three, 4)
    assert due.sellable_qty.tolist() == [40, 200, 50]
    assert due.locked_until_session.tolist() == [-1, 6, -1]
    for until in (-1, 5):
        free, change = convert_holding(holding(100), 0, Fraction(110, 100), 11_000.0, 0,
                                       session=5, locked_until_session=until)  # fmt: skip
        assert (change.locked_qty, int(free.sellable_qty[0])) == (0, 110)
    # #914 Decisions, 13: 110 with 10 locked, 2-for-1: 220, 20 locked, the session unchanged.
    split, _ = convert_holding(state, 0, Fraction(2, 1), 10_000.0, 0, session=6)
    assert (int(split.qty[0]), int(split.sellable_qty[0]), int(split.locked_until_session[0])) == (
        220, 200, 8)  # fmt: skip
    # Decisions, 16: 105 sellable and 5 locked, 1-for-2: 55, 52 sellable (105 / 2 brought down)
    # and 3 locked until their session.
    five = replace(holding(110), sellable_qty=np.array([105]),
                   locked_until_session=np.array([8], np.int32))  # fmt: skip
    cut, _ = convert_holding(five, 0, Fraction(1, 2), 1000.0, 0, session=6)
    assert (int(cut.qty[0]), int(cut.sellable_qty[0]), int(cut.locked_until_session[0])) == (
        55, 52, 8)  # fmt: skip
    # Decisions, 17: 100, a 2-for-1 split and a 0.10 dividend on one date: 220, 20 locked.
    both, _ = convert_holding(holding(100), 0, Fraction(22, 10), 1000.0, 0, session=5,
                              locked_until_session=8, free_ratio=Fraction(2))  # fmt: skip
    assert (int(both.qty[0]), int(both.sellable_qty[0]), int(both.locked_until_session[0])) == (
        220, 200, 8)  # fmt: skip
    # Paid at this session, nothing is locked: the split's ratio is not kept apart then.
    paid, _ = convert_holding(holding(100), 0, Fraction(22, 10), 1000.0, 0, session=5,
                              locked_until_session=5, free_ratio=Fraction(2))  # fmt: skip
    assert (int(paid.sellable_qty[0]), int(paid.locked_until_session[0])) == (220, -1)
    # A new lock until another session than the one already there is not guessed, nor is a
    # fraction with no previous close to price it.
    with pytest.raises(NotImplementedError, match="until two sessions"):
        convert_holding(state, 0, Fraction(11, 10), 1000.0, 0, session=6, locked_until_session=9)
    with pytest.raises(NotImplementedError, match="without a previous raw close"):
        convert_holding(holding(7), 0, Fraction(1, 3), np.nan, 0, session=5)
