"""Spec 5.6.7 "Buy cash allocation", step (2): when the scaled orders still need more than the
cash, the one with the highest fill ratio gives up a share first (T3.5d, #913). At zero cost
the need is the rounded price alone, and half a minor unit a share makes the scaled orders
overshoot. Expected values are written by hand."""

from __future__ import annotations

import numpy as np
import pytest

from nexusbt.execution import _step

pytestmark = pytest.mark.unit


def test_trim_order_highest_fill_ratio_first() -> None:
    # Three buys at 0.5 won a share (minor unit 1 won), cash 4 won: A and B of 4 shares, C of
    # 2. They need 2 + 2 + 1 = 5, so k = 0.8: 3, 3 and 1 share (3.2, 3.2 and 1.6 floored),
    # which need 2 + 2 + 1 = 5 again, since 1.5 and 0.5 round half up. Fill ratios 3/4, 3/4 and
    # 1/2: A and B are the highest, and the tie goes to the lower instrument, A. With A at 2
    # the need is 1 + 2 + 1 = 4, within the cash.
    wanted, prices = np.array([4, 4, 2]), np.array([0.5, 0.5, 0.5])
    lot, where = np.ones(3, np.int64), np.arange(3, dtype=np.int32)
    assert _step.need(np.array([3, 3, 1]), prices, 0).tolist() == [2, 2, 1]
    assert _step.allocate(wanted, prices, lot, where, 4, 0).tolist() == [2, 3, 1]
    # Not the order the orders were made in: with the rows the other way round, each
    # instrument still gets the same shares (A 2, B 3, C 1), where "the last order loses"
    # would give C 0 and "the first row loses" would move the cut with the rows.
    for rows in ([2, 1, 0], [1, 2, 0], [0, 2, 1]):
        got = _step.allocate(wanted[rows], prices[rows], lot, where[rows], 4, 0)
        assert dict(zip(where[rows].tolist(), got.tolist(), strict=True)) == {0: 2, 1: 3, 2: 1}
    # The ratio before the instrument: with A asking for 2 and B and C for 4, k = 0.8 gives 1,
    # 3 and 3 (1.6 and 3.2 floored), which need 1 + 2 + 2 = 5. The ratios are 1/2, 3/4 and 3/4,
    # so B gives up a share, not A, the lowest instrument: 1 + 1 + 2 = 4.
    assert _step.allocate(np.array([2, 4, 4]), prices, lot, where, 4, 0).tolist() == [1, 2, 3]
    # A share is given up only while the need is above the cash: with C asking for 1 share,
    # k = 4/5 leaves C at 0 (0.8 floored) and A and B at 3, which need 2 + 2 = 4, the cash.
    assert _step.allocate(np.array([4, 4, 1]), prices, lot, where, 4, 0).tolist() == [3, 3, 0]
