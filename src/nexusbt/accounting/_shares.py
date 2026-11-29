"""Whole shares from a float quantity (spec 5.6.1, "Integer share arithmetic" (2))."""

from __future__ import annotations

import numpy as np

from nexusbt.accounting._state import F64, I64

#: How near a whole number a quantity is that whole number, not the one below it.
WHOLE_TOLERANCE = 1e-6


def floor_shares(x: F64) -> I64:
    """`x` rounded down to whole shares, except that a value within 1e-6 of a whole number is
    that number: the float product 0.57 x 100000 / 1000 = 56.99999999999999 is 57 shares."""
    nearest = np.rint(x)
    whole: I64 = np.where(np.abs(x - nearest) <= WHOLE_TOLERANCE, nearest, np.floor(x)).astype(
        np.int64
    )
    return whole


def floor_lot(x: F64, lot: I64) -> I64:
    """`x` shares rounded down to whole lots: `lot x floor_shares(x / lot)`."""
    return lot * floor_shares(x / lot)
